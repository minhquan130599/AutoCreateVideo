"""Production engine: every "Bắt đầu" creates a task; any number of tasks run side by side.

All tasks share one pool of Muse accounts. Each account runs at most
`account_max_chats` chats at once (over every task), so several people can start
tasks without overloading one account; a job waits until an account is free.
Tasks are saved in autovideo.db (tasks table) and kept as history.
"""
from __future__ import annotations

import asyncio
import io
import json
import random
import re
import shutil
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from PIL import Image

from .config import OUTPUT_DIR, STORYBOARD_MODES, dola_duration, load_settings
from .db import Database, task_summary, write_task
from .images import shrink_copy
from .storyboard import split_storyboard, storyboard_video_note
from .library import Library
from .products import ProductStore
from .versions import code_versions
from .muse_flow import (
    MuseClient,
    MuseConnection,
    expected_keys,
    image_key,
    key_order,
    mp4_complete,
    mp4_duration,
    send_and_collect_images,
    send_and_collect_videos,
    video_name,
)
from .dola import dola_rules, generate_video as dola_generate
from .voiceover import FFMPEG, clean_lines as voice_lines, dub_video
from .videoscript import dola_prompt, extract_variants, generate_scripts

FINAL_VARIANT = {"done", "failed", "stopped"}
# (vi, en) — TikTok flags videos whose pack differs from the listing; same rule VideoScript now writes.
PACKAGING_RULE = (
    "Bao bì chỉ có MỘT mẫu duy nhất trong toàn video, sao chép đúng ảnh bao bì (ảnh đính kèm đầu tiên): cùng hình dạng, "
    "chất liệu, màu nắp/miệng túi, màu nền nhãn, bố cục, logo và vị trí chữ; không thiết kế lại, không đổi màu, không tự "
    "viết chữ mới, không đổi giữa các cảnh. Mọi gói trong thùng giống hệt nhau. Nhãn quay về máy ở khoảng cách vừa, "
    "không cận cảnh sát vào chữ trên nhãn. Bao bì trong ảnh không có nhãn thì giữ trơn, không tự in tên, logo hay nhãn.",
    "There is exactly ONE packaging design in the whole video, copied from the packaging photo (the first attachment): "
    "same shape, material, cap/zip color, label background color, layout, logo and text positions; no redesign, no "
    "recoloring, no new text, no change between shots. Every pack in the box is identical. Show the label from a medium "
    "distance, never an extreme close-up of the label text. Packaging with no label in the photos stays plain: no "
    "invented name, logo or label.",
)
SAVE_DELAY = 1.0  # seconds: progress of a running task is written at most this often


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def safe_name(value: str) -> str:
    return re.sub(r"[^\w.-]+", "_", value, flags=re.UNICODE).strip("_") or "item"


def file_url(path: Path) -> str:
    return "/files/" + path.relative_to(OUTPUT_DIR).as_posix()


TRANSIENT_RE = re.compile(
    r"HTTP 5\d\d|status(?: code)?:? 5\d\d|websocket|connection (?:closed|reset|refused|lost)"
    r"|connectionclosed|timed? ?out|temporarily|bad gateway|service unavailable",
    re.IGNORECASE,
)


def is_transient(exc: BaseException) -> bool:
    """Network / gateway failures worth retrying (not Muse refusing the task)."""
    if isinstance(exc, (ConnectionError, TimeoutError, OSError)):
        return True
    return bool(TRANSIENT_RE.search(f"{type(exc).__name__}: {exc}"))


def fill_suffix(template: str, scene_count: int, duration: int) -> str:
    template = (template or "").strip()
    if not template:
        return ""
    return "\n\n" + (template.replace("{count}", str(scene_count))
                     .replace("{duration}", str(duration)))


VARIANT_HEAVY_FIELDS = ("image_prompt", "video_prompt", "muse_reply", "logs", "storyboard_prompt")
WAITING = {"need_storyboard"}  # waits for the user (a storyboard upload); not in flight


def slim_run(run: dict[str, Any]) -> dict[str, Any]:
    """Copy of a task without the per-video prompts / Muse replies / logs."""
    products = []
    for product in run.get("products", []):
        variants = [
            {**{k: v for k, v in variant.items() if k not in VARIANT_HEAVY_FIELDS},
             "logs_count": len(variant.get("logs") or [])}
            for variant in product.get("variants", [])
        ]
        products.append({**{k: v for k, v in product.items() if k != "logs"}, "variants": variants})
    return {**{k: v for k, v in run.items() if k != "settings"}, "products": products}


def interrupt(run: dict[str, Any], reason: str) -> bool:
    """Mark everything still in flight as stopped; True when something changed."""
    changed = False
    for product in run.get("products", []):
        if product.get("stage") in ("script_queued", "script"):
            product.update(stage="failed", message=reason)
            changed = True
        for variant in product.get("variants", []):
            if variant.get("stage") not in FINAL_VARIANT | WAITING:
                variant.update(stage="stopped", message=reason)
                changed = True
    if run.get("status") == "running":
        run["status"] = "stopped"
        run.setdefault("finished_at", now())
        changed = True
    return changed


# ---------------------------------------------------------------- accounts

def load_accounts(accounts_dir: Path) -> list[dict[str, Any]]:
    """Muse accounts managed by MuseAI-API (accounts.json + one session dir each).

    An account is usable only when MuseAI-API reports it "ready". A cookies.json file alone is
    not enough: an expired session ("needs_login") or an unfinished login ("pending_otp") keeps
    its old cookies, and handing tasks to those accounts made every one of them fail.
    """
    try:
        records = json.loads((accounts_dir / "accounts.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    accounts = []
    for record in records if isinstance(records, list) else []:
        account_id = record.get("id")
        if not account_id:
            continue
        state_dir = accounts_dir / account_id
        has_session = (state_dir / "cookies.json").exists()
        # Records written before MuseAI-API tracked a status have none: the session file decides.
        status = record.get("status")
        ready = status is None or status == "ready"
        accounts.append({
            "id": account_id,
            "label": record.get("label") or record.get("email") or account_id[:8],
            "enabled": bool(record.get("enabled", True)),
            "has_session": has_session,
            "status": status,
            "last_error": record.get("last_error"),
            "usable": bool(record.get("enabled", True)) and has_session and ready,
            "state_dir": str(state_dir),
        })
    return accounts


class AccountPool:
    """Muse chats in use per account, shared by every task."""

    def __init__(self) -> None:
        self.busy: dict[str, int] = {}
        self._changed = asyncio.Condition()

    async def acquire(self) -> dict[str, Any]:
        async with self._changed:
            while True:
                settings = load_settings()
                accounts = [a for a in load_accounts(Path(settings["muse_accounts_dir"])) if a["usable"]]
                if not accounts:
                    raise RuntimeError("Không có tài khoản Muse sẵn sàng (đăng nhập trong MuseAI-API)")
                limit = settings["account_max_chats"]
                free = [a for a in accounts if self.busy.get(a["id"], 0) < limit]
                if free:
                    # The least busy account first, so work spreads over all accounts.
                    account = min(free, key=lambda a: self.busy.get(a["id"], 0))
                    self.busy[account["id"]] = self.busy.get(account["id"], 0) + 1
                    return account
                try:
                    # Also re-checks now and then: accounts may be added / logged in meanwhile.
                    await asyncio.wait_for(self._changed.wait(), 30)
                except asyncio.TimeoutError:
                    pass

    async def release(self, account_id: str) -> None:
        async with self._changed:
            self.busy[account_id] = max(0, self.busy.get(account_id, 0) - 1)
            self._changed.notify_all()

    def usage(self) -> dict[str, int]:
        return {k: v for k, v in self.busy.items() if v}


# ---------------------------------------------------------------- one task

class TaskRunner:
    def __init__(self, manager: "TaskManager", run: dict[str, Any]) -> None:
        self.manager = manager
        self.run = run
        self.settings: dict[str, Any] = {}
        self.workers: list[dict[str, Any]] = []
        self._task: asyncio.Task | None = None
        self._queue: asyncio.Queue | None = None
        self._dirty = False
        self._flush_handle: asyncio.TimerHandle | None = None
        self._slots: dict[int, dict[str, Any]] = {}  # worker id -> Muse account + connection in use

    # ---- persistence (debounced: a running task changes many times a second)
    def save(self) -> None:
        self._dirty = True
        if self._flush_handle is not None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self.flush()
            return
        self._flush_handle = loop.call_later(SAVE_DELAY, self.flush)

    def flush(self) -> None:
        if self._flush_handle is not None:
            self._flush_handle.cancel()
            self._flush_handle = None
        if not self._dirty:
            return
        self._dirty = False
        with self.manager.database.connect() as db:
            write_task(db, self.run)

    # ---- state helpers
    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def log(self, item: dict[str, Any], text: str) -> None:
        item.setdefault("logs", []).append(f"[{datetime.now():%H:%M:%S}] {text}")
        del item["logs"][:-60]
        item["message"] = text
        item["updated_at"] = now()
        self.save()

    def start(self, settings: dict[str, Any]) -> None:
        self.settings = dict(settings)
        # What produced this task's videos: code versions + generation mode (for error reports).
        self.run["versions"] = code_versions()
        self.run["mode"] = {
            "skip_images": settings["skip_images"],
            "image_mode": settings["image_mode"],
            "muse_mode": settings["vs_muse_mode"],
            "duration": settings["vs_video_duration"],
            "scenes": settings["vs_num_scenes"],
            "model": settings["vs_model"],
            "engine": settings["video_engine"],
        }
        self.run["settings"] = {k: v for k, v in settings.items() if k not in ("vs_api_key", "dola_api_key")}
        self.run["status"] = "running"
        self.run.pop("finished_at", None)
        self.save()
        self._task = asyncio.create_task(self._run_all(), name=f"autovideo-task-{self.run['id']}")

    async def stop(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass

    # ---- pipeline
    async def _run_all(self) -> None:
        settings = self.settings
        run = self.run
        self._queue = asyncio.Queue()
        self.workers = [
            {"id": i + 1, "status": "idle", "current": None, "account_label": None, "done": 0, "failed": 0}
            for i in range(settings["threads"])
        ]
        cancelled = False
        workers: list[asyncio.Task] = []
        try:
            accounts = [a for a in load_accounts(Path(settings["muse_accounts_dir"])) if a["usable"]]
            if not accounts and self._muse_needed():
                reason = "Không có tài khoản Muse sẵn sàng (đăng nhập trong MuseAI-API)"
                for product in run["products"]:
                    if product["stage"] == "script_queued":
                        product.update(stage="failed", message=reason)
                    for variant in product["variants"]:
                        if variant["stage"] == "queued":
                            variant.update(stage="failed", message=reason, error=reason)
                return
            workers = [asyncio.create_task(self._worker(w)) for w in self.workers]
            script_sem = asyncio.Semaphore(settings["script_concurrency"])
            await asyncio.gather(*(
                self._prepare_product(product, script_sem) for product in run["products"]
            ))
            for _ in workers:
                self._queue.put_nowait(None)
            await asyncio.gather(*workers)
            while True:
                # Storyboards uploaded while this task was running: their videos are queued now.
                late = [(p, v) for p in run["products"] for v in p["variants"] if v["stage"] == "queued"]
                if not late:
                    break
                self._queue = asyncio.Queue()
                for job in late:
                    self._queue.put_nowait(job)
                workers = [asyncio.create_task(self._worker(w)) for w in self.workers]
                for _ in workers:
                    self._queue.put_nowait(None)
                await asyncio.gather(*workers)
        except asyncio.CancelledError:
            cancelled = True
            interrupt(run, "Đã dừng")
            raise
        finally:
            # Stopped while scripts were still being written: the Muse workers are
            # not part of that gather and must be stopped too.
            for task in workers:
                task.cancel()
            if workers:
                await asyncio.gather(*workers, return_exceptions=True)
            for worker in self.workers:
                worker.update(status="stopped", current=None)
            for product in run["products"]:
                self._refresh_product(product)
            run["status"] = "stopped" if cancelled else "finished"
            run["finished_at"] = now()
            self._dirty = True
            self.flush()
            self.manager._finished(self)

    def _refresh_product(self, product: dict[str, Any]) -> None:
        variants = product["variants"]
        if not variants:
            return
        stages = [v["stage"] for v in variants]
        done = stages.count("done")
        waiting = sum(s in WAITING for s in stages)
        if waiting and all(s in FINAL_VARIANT | WAITING for s in stages):
            product["stage"] = "waiting"
            product["message"] = f"Chờ storyboard: {waiting} video · đã xong {done}/{len(stages)}"
        elif all(s in FINAL_VARIANT for s in stages):
            product["stage"] = "done" if done == len(stages) else ("partial" if done else "failed")
            product["message"] = f"Hoàn tất {done}/{len(stages)} video"
        else:
            product["stage"] = "producing"
            product["message"] = f"Đang sản xuất: {done}/{len(stages)} video xong"

    def _product_dir(self, product: dict[str, Any]) -> Path:
        return OUTPUT_DIR / self.run["id"] / safe_name(product["name"])

    async def _prepare_product(self, product: dict[str, Any], sem: asyncio.Semaphore) -> None:
        """Generate scripts (if needed) and enqueue the product's videos."""
        if not product["variants"] and product["stage"] == "script_queued":
            async with sem:
                await self._generate_scripts(product)
        for variant in product["variants"]:
            if variant["stage"] == "queued":
                self._queue.put_nowait((product, variant))
        self._refresh_product(product)
        self.save()

    async def _generate_scripts(self, product: dict[str, Any]) -> None:
        settings = self.settings
        images = self.manager.products.image_paths(product["name"])[: settings["vs_max_product_images"]]
        product["stage"] = "script"
        product["started_at"] = now()
        self.log(product, f"Gọi VideoScript với {len(images)} ảnh sản phẩm")

        def tick(seconds: int) -> None:
            product["message"] = f"VideoScript đang viết kịch bản… {seconds}s"

        try:
            result = await generate_scripts(settings, images, on_tick=tick)
            variants = extract_variants(result)
            if not variants:
                raise RuntimeError("VideoScript không trả về kịch bản hợp lệ")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            product["stage"] = "failed"
            product["error"] = str(exc)
            self.log(product, f"Lỗi tạo kịch bản: {exc}")
            return

        out_dir = self._product_dir(product)
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "scripts.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8"
        )
        product["scripts_url"] = file_url(out_dir / "scripts.json")
        # Which images the Muse prompt was written for (see _produce_variant).
        product["image_source"] = settings["image_mode"]  # product | scenes | storyboard | storyboard_manual
        product["product_name"] = (result.get("data") or {}).get("product_analysis", {}).get("product_name")
        self.manager.products.fill_display_name(product["name"], product["product_name"])
        for item in variants:
            vdir = out_dir / f"v{item['index']}"
            vdir.mkdir(parents=True, exist_ok=True)
            (vdir / "script.json").write_text(
                json.dumps(item["script"], ensure_ascii=False, indent=1), encoding="utf-8"
            )
            product["variants"].append({
                "id": uuid.uuid4().hex[:10],
                "index": item["index"],
                "title": item["title"],
                "concept": item["concept"],
                "caption": item["caption"],
                "hashtags": item["hashtags"],
                "image_target": item["image_target"],
                "image_prompt": item["image_prompt"],
                "video_prompt": item["video_prompt"],
                "dola_prompt": item.get("dola_prompt") or "",
                "storyboard_prompt": item.get("storyboard_prompt") or "",
                "storyboard_frames": item.get("storyboard_frames") or [],
                "script_seconds": settings["vs_video_duration"],
                "stage": "need_storyboard" if settings["image_mode"] == "storyboard_manual" else "queued",
                "message": ("Chờ bạn tạo storyboard (copy prompt sang ChatGPT) rồi tải ảnh lên"
                            if settings["image_mode"] == "storyboard_manual" else "Chờ luồng rảnh"),
                "images": [],
                "image_rounds": 0,
                "video": None,
                "session_id": None,
                "worker": None,
                "account_label": None,
                "error": None,
                "logs": [],
            })
        product["stage"] = "scripted"
        self.log(product, f"Đã tạo {len(variants)} kịch bản")

    def _engine(self, variant: dict[str, Any]) -> str:
        return variant.get("engine") or self.settings["video_engine"]

    def _images_ready(self, product: dict[str, Any], variant: dict[str, Any]) -> bool:
        img_dir = self._product_dir(product) / f"v{variant['index']}" / "images"
        existing = [img_dir / Path(item["url"]).name for item in variant.get("images") or []]
        return len(existing) >= variant["image_target"] and all(p.exists() for p in existing)

    def _needs_muse(self, product: dict[str, Any], variant: dict[str, Any]) -> bool:
        """Muse makes every image and the Muse videos; a Dola video from product photos
        or from images made earlier needs no Muse chat at all."""
        if self._engine(variant) == "muse":
            return True
        return product.get("image_source") != "product" and not self._images_ready(product, variant)

    def _muse_needed(self) -> bool:
        for product in self.run["products"]:
            if not product["variants"]:
                if self.settings["video_engine"] == "muse" or self.settings["image_mode"] in ("scenes", "storyboard"):
                    return True
            if any(self._needs_muse(product, v) for v in product["variants"] if v["stage"] == "queued"):
                return True
        return False

    async def _release_muse(self, worker: dict[str, Any]) -> None:
        slot = self._slots.pop(worker["id"], None)
        if slot:
            if slot.get("connection") is not None:
                await slot["connection"].reset()
            await self.manager.pool.release(slot["account"]["id"])

    async def _worker(self, worker: dict[str, Any]) -> None:
        pool = self.manager.pool
        while True:
            job = await self._queue.get()
            if job is None:
                break
            product, variant = job
            worker.update(status="waiting", current=f"{product['name']} · KB{variant['index']}", account_label=None)
            connection = None
            try:
                if self._needs_muse(product, variant):
                    variant["message"] = "Chờ tài khoản Muse rảnh"
                    account = await pool.acquire()
                    # One fresh connection (and chat) per video on the account it got.
                    connection = MuseConnection(Path(account["state_dir"]))
                    self._slots[worker["id"]] = {"account": account, "connection": connection}
                    worker.update(status="busy", account_label=account["label"])
                else:
                    worker.update(status="busy", account_label="Dola")
                await self._produce_with_retry(connection, worker, product, variant)
                worker["done"] += 1
            except asyncio.CancelledError:
                variant.update(stage="stopped", message="Đã dừng")
                raise
            except Exception as exc:
                worker["failed"] += 1
                variant["stage"] = "failed"
                variant["error"] = str(exc)
                variant["finished_at"] = now()
                self.log(variant, f"Lỗi: {exc}")
            finally:
                await self._release_muse(worker)
                worker.update(status="idle", current=None)
                self._refresh_product(product)
                self.save()

    async def _produce_with_retry(
        self,
        connection: MuseConnection,
        worker: dict[str, Any],
        product: dict[str, Any],
        variant: dict[str, Any],
    ) -> None:
        """Muse's gateway sometimes answers 502/503 or drops the websocket; those
        are retried on a fresh connection after a growing pause."""
        retries = self.settings["muse_retries"]
        for attempt in range(retries + 1):
            try:
                await self._produce_variant(connection, worker, product, variant)
                return
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if attempt >= retries or not is_transient(exc):
                    raise
                if connection is not None:
                    await connection.reset()
                wait = 30 * (attempt + 1)
                variant["stage"] = "queued"
                self.log(variant, f"Lỗi tạm thời ({exc}); thử lại sau {wait}s "
                                  f"(lần {attempt + 1}/{retries})")
                await asyncio.sleep(wait)

    async def _produce_variant(
        self,
        connection: MuseConnection,
        worker: dict[str, Any],
        product: dict[str, Any],
        variant: dict[str, Any],
    ) -> None:
        settings = self.settings
        vdir = self._product_dir(product) / f"v{variant['index']}"
        img_dir = vdir / "images"
        variant.update(
            worker=worker["id"], account_label=worker["account_label"],
            started_at=now(), finished_at=None, error=None,
        )
        target = variant["image_target"]
        # A new Muse chat (thread) for every video; the id is a fresh UUID.
        session_id = str(uuid.uuid4())
        variant["session_id"] = session_id

        engine = variant["engine"] = self._engine(variant)
        if connection is not None and worker["id"] in self._slots:  # (a retry after a Dola error has none)
            self.log(variant, f"Luồng {worker['id']} ({worker['account_label']}) kết nối Muse")
            await connection.get()
        else:
            self.log(variant, f"Luồng {worker['id']} tạo video bằng Dola")

        existing = [img_dir / Path(item["url"]).name for item in variant["images"]]
        # The Muse prompt was written for one image source when the scripts were made;
        # keep using that source even if the setting changed since.
        skip_images = product.get("image_source") == "product"
        variant["skip_images"] = skip_images
        send_dir = vdir / "send"
        if skip_images:
            # No-image mode: Muse renders the video straight from the real product photos.
            refs = self._product_refs(product, vdir / "refs")
            images = []
            self.log(variant, f"Bỏ qua bước tạo ảnh, dùng {len(refs)} ảnh sản phẩm gốc làm tham chiếu")
        elif len(existing) >= target and all(p.exists() for p in existing):
            images = existing[:target]
            self.log(variant, f"Dùng lại {len(images)} ảnh đã tạo trước đó")
        elif product.get("image_source") == "storyboard_manual":
            raise RuntimeError("Chưa có storyboard: copy prompt storyboard sang ChatGPT rồi tải ảnh lên")
        elif product.get("image_source") == "storyboard":
            images = await self._produce_storyboard(connection, variant, product, session_id, vdir)
        else:
            images = await self._produce_images(connection, variant, product, session_id, img_dir)
        storyboard = vdir / Path(variant["storyboard"]).name if variant.get("storyboard") else None
        whole_storyboard = (storyboard is not None and storyboard.is_file() and not skip_images
                            and settings["vs_muse_mode"] != "shot")

        # ---- video
        variant["stage"] = "video"
        if engine == "dola":
            # The Muse chat is no longer needed: free it for other videos while Dola renders.
            await self._release_muse(worker)
            finals = await self._produce_video_dola(variant, product, refs if skip_images else images, vdir, skip_images)
            finals = await self._voiceover(variant, finals, vdir)
            variant.update(video=file_url(finals[0]), videos=[file_url(v) for v in finals],
                           stage="done", finished_at=now(), account_label="Dola")
            self.log(variant, "Hoàn tất: video Dola")
            self.manager.library.add_from_variant(self.run, product, variant)
            return
        shutil.rmtree(send_dir, ignore_errors=True)
        # Attachment order matters: scene images 1A, 1B, 2..N are referenced by position
        # in the Muse prompt; in no-image mode only product photos are sent.
        if whole_storyboard:
            # Every generation gets all images: the cut panels (sharp, numbered like the scene
            # images in the prompt) plus the whole storyboard last, for the overall look.
            attachments = [shrink_copy(path, send_dir / f"{i + 1:02d}.jpg") for i, path in enumerate(images)]
            attachments.append(shrink_copy(storyboard, send_dir / f"{len(images) + 1:02d}_storyboard.jpg", max_dim=2048))
        else:
            attachments = [
                shrink_copy(path, send_dir / f"{i + 1:02d}.jpg")
                for i, path in enumerate(refs if skip_images else images)
            ]
        keys = [img.get("key") or str(i + 1) for i, img in enumerate(variant["images"])]
        prompt = (settings["video_prefix"].replace("{count}", str(len(attachments)))
                  + (storyboard_video_note(keys, settings["vs_prompt_language"] != "en") + "\n\n"
                     if whole_storyboard else "")
                  + variant["video_prompt"]
                  + fill_suffix(settings["video_suffix"], len(attachments),
                                settings["vs_video_duration"]))
        if "MỘT mẫu" not in prompt and "ONE packaging" not in prompt:
            # Scripts written before the one-packaging rule (e.g. a video remade from the library).
            prompt += "\n\n" + PACKAGING_RULE[settings["vs_prompt_language"] == "en"]
        finals = await self._produce_video(connection, variant, session_id, attachments, prompt, vdir)
        await self._release_muse(worker)  # the voice-over needs no Muse chat
        finals = await self._voiceover(variant, finals, vdir)
        variant["video"] = file_url(finals[0])
        variant["videos"] = [file_url(v) for v in finals]
        variant["stage"] = "done"
        variant["finished_at"] = now()
        self.log(variant, f"Hoàn tất: {len(finals)} video hoàn chỉnh")
        self.manager.library.add_from_variant(self.run, product, variant)

    async def _voiceover(self, variant: dict[str, Any], finals: list[Path], vdir: Path) -> list[Path]:
        """Voice-over on the main video when it is on: the TTS voice reads the script's lines over the
        muted video. The original is kept next to it; any failure keeps the video without voice."""
        settings = self.settings
        if not settings.get("voice_enabled") or not finals:
            return finals
        lines = variant.get("voiceover")
        if not lines:
            try:  # remade from the library: read the lines from the saved script
                lines = json.loads((vdir / "script.json").read_text(encoding="utf-8")).get("voiceover")
            except (OSError, ValueError, AttributeError):
                lines = None
        if not voice_lines(lines):
            self.log(variant, "Lồng tiếng: kịch bản không có lời thoại (tạo khi chưa bật lồng tiếng) — giữ tiếng gốc")
            return finals
        variant["stage"] = "voice"
        source = finals[0]
        target = source.with_name(source.stem + "_longtieng.mp4")
        try:
            await dub_video(settings, FFMPEG, source, lines, target, on_status=lambda text: self.log(variant, text))
        except Exception as exc:  # noqa: BLE001 - the video itself is fine, only the voice failed
            self.log(variant, f"Lồng tiếng lỗi, giữ video tiếng gốc: {exc}")
            variant["voice_error"] = str(exc)[:300]
            return finals
        variant["video_raw"] = file_url(source)
        variant.pop("voice_error", None)
        self.log(variant, f"Lồng tiếng xong ({settings.get('voice_id') or 'giọng mặc định'})")
        return [target, *finals[1:]]

    async def _produce_video_dola(self, variant: dict[str, Any], product: dict[str, Any], sources: list[Path],
                                  vdir: Path, from_product: bool) -> list[Path]:
        settings = self.settings
        prompt = variant.get("dola_prompt") or ""
        if not prompt:
            try:  # scripts made before Dola support: read it from the saved script
                prompt = dola_prompt(json.loads((vdir / "script.json").read_text(encoding="utf-8")))
            except (OSError, ValueError):
                prompt = ""
            variant["dola_prompt"] = prompt
        if not prompt:
            raise RuntimeError("Kịch bản không có prompt dòng thời gian cho Dola")
        full_prompt = prompt + "\n\n" + dola_rules(from_product, settings["vs_prompt_language"] != "en")
        seconds = dola_duration(settings, int(variant.get("script_seconds") or settings["vs_video_duration"]))
        images = sources[: settings["dola_max_images"]]
        video_dir = vdir / "video"
        shutil.rmtree(video_dir, ignore_errors=True)
        variant.update(clips=[], video=None, videos=[])
        self.log(variant, f"Gửi {len(images)} ảnh + prompt lên Dola ({settings['dola_model']}, {seconds}s)")
        target = video_dir / f"{safe_name(product['name'])}_v{variant['index']}_dola_{seconds}s.mp4"

        def status(text: str) -> None:
            variant["message"] = text
            self.log(variant, text)

        path = await dola_generate(settings, prompt=full_prompt, images=images, duration=seconds,
                                   ratio=settings["vs_aspect_ratio"], target=target, on_status=status)
        if not mp4_complete(path):
            raise RuntimeError("Video Dola tải về bị thiếu dữ liệu")
        return [path]

    @staticmethod
    async def _download(connection: MuseConnection, kind: str, ref: Any, path: Path) -> Path:
        """Download through the current connection, reconnecting once if it broke.
        A video that arrives cut short (no `moov` index: it never plays) counts as a failed download."""
        for attempt in range(2):
            try:
                client = await connection.get()
                fetch = client.download_video if kind == "video" else client.download_image
                saved = await asyncio.wait_for(fetch(ref, path), 300)
                if kind == "video" and not mp4_complete(Path(saved)):
                    raise RuntimeError(f"video tải về bị thiếu dữ liệu ({Path(saved).stat().st_size // 1024} KB)")
                return saved
            except asyncio.CancelledError:
                raise
            except Exception:
                await connection.reset()
                if attempt:
                    raise
        raise RuntimeError("unreachable")

    async def _produce_video(
        self,
        connection: MuseConnection,
        variant: dict[str, Any],
        session_id: str,
        attachments: list[Path],
        prompt: str,
        vdir: Path,
    ) -> list[Path]:
        """Muse either renders one video directly, or renders one clip per scene
        and stitches them later (sometimes only after a "tiếp"). Every Muse video
        is downloaded to clips/; only a finished video is copied to video/."""
        settings = self.settings
        target_seconds = settings["vs_video_duration"]
        clips_dir, video_dir = vdir / "clips", vdir / "video"
        shutil.rmtree(clips_dir, ignore_errors=True)
        shutil.rmtree(video_dir, ignore_errors=True)
        clips_dir.mkdir(parents=True, exist_ok=True)
        variant.update(clips=[], video=None, videos=[])
        known: set[str] = set()
        finals: list[Path] = []

        for attempt in range(1, settings["video_attempts"] + 1):
            turn: list[Path] = []
            if attempt == 1:
                message, files = prompt, attachments
                self.log(variant, f"Gửi {len(files)} ảnh + prompt video lên Muse")
            else:
                message = (settings["video_retry_message"]
                           .replace("{duration}", str(target_seconds)))
                # This message carries no files: every generation still gets all the images sent above.
                message += (" Mỗi lượt tạo video đều gửi kèm TẤT CẢ ảnh đã đính kèm ở trên."
                            if settings["vs_prompt_language"] != "en" else
                            " Every video generation must include ALL the images attached above.")
                files = []
                self.log(variant, f"Chưa có video hoàn chỉnh, nhắn Muse làm tiếp (lần {attempt - 1})")

            async def on_new(ref: Any) -> bool:
                path = clips_dir / video_name(ref)
                if path.suffix.lower() != ".mp4":
                    path = path.with_name(path.name + ".mp4")
                try:
                    await self._download(connection, "video", ref, path)
                except Exception as exc:
                    self.log(variant, f"Không tải được video {path.name}: {exc}")
                    return False
                seconds = mp4_duration(path)
                turn.append(path)
                variant["clips"].append({"url": file_url(path), "seconds": seconds})
                self.log(variant, f"Muse trả video {path.name} ({seconds or '?'}s)")
                # A stitched video reaches the script length; single clips cap at ~10s.
                if seconds and target_seconds > 10 and seconds >= 0.9 * target_seconds:
                    finals.append(path)
                    return True
                return False

            def progress(count: int, text: str) -> None:
                variant["message"] = f"Lượt video {attempt}: Muse đã trả {count} video"
                if text:
                    variant["muse_reply"] = text[-800:]

            _, reply = await send_and_collect_videos(
                connection,
                session_id=session_id,
                prompt=message,
                attachments=files,
                known=known,
                timeout=settings["video_timeout"],
                idle_seconds=settings["video_idle_seconds"],
                on_new=on_new,
                on_progress=progress,
                on_issue=lambda text: self.log(variant, text),
            )
            if reply:
                variant["muse_reply"] = reply[-800:]
            # Exactly one video in a turn, with no scene clips before it, is
            # Muse rendering the whole script in one go.
            if not finals and len(turn) == 1 and len(variant["clips"]) == 1:
                finals.append(turn[0])
            if finals:
                video_dir.mkdir(parents=True, exist_ok=True)
                return [Path(shutil.copy2(path, video_dir / path.name)) for path in finals]
            if turn:
                self.log(variant, f"Lượt video {attempt}: {len(turn)} clip cảnh, chưa có video ghép hoàn chỉnh")
        raise RuntimeError(
            f"Muse chưa trả video hoàn chỉnh sau {settings['video_attempts']} lượt "
            f"({len(variant['clips'])} clip cảnh trong clips/). "
            f"Phản hồi Muse: {(variant.get('muse_reply') or '')[-300:]}"
        )

    async def _produce_images(
        self,
        connection: MuseConnection,
        variant: dict[str, Any],
        product: dict[str, Any],
        session_id: str,
        img_dir: Path,
    ) -> list[Path]:
        settings = self.settings
        target = variant["image_target"]
        shutil.rmtree(img_dir, ignore_errors=True)
        img_dir.mkdir(parents=True, exist_ok=True)
        variant.update(stage="images", images=[], image_rounds=0)

        product_refs = self._product_refs(product, img_dir.parent / "refs")

        # One entry per image slot. Muse labels its images ("Ảnh 1B — ..."), may
        # deliver them out of order, or redo one; the label key keeps one
        # image per slot and the final scene order.
        saved: list[dict[str, Any]] = []
        known: set[str] = set()
        expected = expected_keys(target)
        empty_rounds = 0

        def publish() -> None:
            ordered = self._ordered(saved)
            variant["images"] = [
                {"url": file_url(item["path"]), "label": item["label"], "key": item["key"]}
                for item in ordered
            ]

        for round_no in range(1, settings["max_image_rounds"] + 1):
            variant["image_rounds"] = round_no
            missing = target - len(saved)
            have_keys = {item["key"] for item in saved if item["key"]}
            missing_keys = [k for k in expected if k not in have_keys]
            label_word = "Image" if settings["vs_prompt_language"] == "en" else "Ảnh"
            missing_list = ", ".join(f"{label_word} {k}" for k in missing_keys[:missing]) or str(missing)
            if round_no == 1:
                prompt = settings["image_prefix"] + variant["image_prompt"]
                if settings["image_suffix"].strip():
                    prompt += "\n\n" + settings["image_suffix"].strip()
                attachments = product_refs
                self.log(variant, f"Lượt 1: gửi {len(attachments)} ảnh sản phẩm + prompt {target} ảnh")
            else:
                prompt = (settings["continue_message"]
                          .replace("{have}", str(len(saved)))
                          .replace("{target}", str(target))
                          .replace("{missing}", str(missing))
                          .replace("{missing_list}", missing_list))
                attachments = []
                self.log(variant, f"Lượt {round_no}: yêu cầu làm tiếp {missing} ảnh ({missing_list})")

            def progress(count: int, text: str, base=len(saved)) -> None:
                variant["message"] = f"Lượt {round_no}: Muse đã trả {count} ảnh mới (đã có {base}/{target})"
                if text:
                    variant["muse_reply"] = text[-800:]

            refs, reply = await send_and_collect_images(
                connection,
                session_id=session_id,
                prompt=prompt,
                attachments=attachments,
                known=known,
                need=missing,
                timeout=settings["image_round_timeout"],
                idle_seconds=settings["image_idle_seconds"],
                on_progress=progress,
                on_issue=lambda text: self.log(variant, text),
            )
            if reply:
                variant["muse_reply"] = reply[-800:]
            added = 0
            for ref in refs:
                known.add(ref.identity)
                key = image_key(ref.label)
                if key not in expected:
                    key = None
                slot = next((item for item in saved if key and item["key"] == key), None)
                if slot is None and len(saved) >= target:
                    continue
                suffix = Path(MuseClient._image_filename_for(ref, 0)).suffix or ".png"
                path = img_dir / f"img_{key or 'x'}_{len(known):02d}{suffix}"
                try:
                    downloaded = await self._download(connection, "image", ref, path)
                except Exception as exc:
                    self.log(variant, f"Không tải được ảnh {ref.label or ''}: {exc}")
                    continue
                if slot is not None:
                    # Muse redid this image: keep the newest version.
                    slot.update(path=downloaded, label=ref.label or "")
                else:
                    saved.append({"path": downloaded, "label": ref.label or "", "key": key})
                    added += 1
                publish()
                self.save()
            self.log(variant, f"Lượt {round_no}: nhận {len(refs)} ảnh ({added} ảnh mới), tổng {len(saved)}/{target}")
            if len(saved) >= target:
                return [item["path"] for item in self._ordered(saved)][:target]
            empty_rounds = empty_rounds + 1 if not added else 0
            if empty_rounds >= 2:
                break
        raise RuntimeError(
            f"Chỉ tạo được {len(saved)}/{target} ảnh sau {variant['image_rounds']} lượt. "
            f"Phản hồi Muse: {(variant.get('muse_reply') or '')[-300:]}"
        )

    async def _produce_storyboard(self, connection: MuseConnection, variant: dict[str, Any],
                                  product: dict[str, Any], session_id: str, vdir: Path) -> list[Path]:
        """Muse draws ONE storyboard with every scene frame; it is cut into the scene images."""
        settings = self.settings
        prompt = variant.get("storyboard_prompt") or ""
        if not prompt:
            raise RuntimeError("Kịch bản không có prompt storyboard (tạo lại kịch bản với VideoScript bản mới)")
        variant.update(stage="images", images=[], image_rounds=1)
        refs = self._product_refs(product, vdir / "refs")
        self.log(variant, f"Gửi {len(refs)} ảnh sản phẩm + prompt storyboard lên Muse")

        def progress(count: int, text: str) -> None:
            variant["message"] = f"Muse đang vẽ storyboard… ({count} ảnh)"
            if text:
                variant["muse_reply"] = text[-800:]

        found, reply = await send_and_collect_images(
            connection, session_id=session_id, prompt=prompt, attachments=refs, known=set(), need=1,
            timeout=settings["image_round_timeout"], idle_seconds=settings["image_idle_seconds"],
            on_progress=progress, on_issue=lambda text: self.log(variant, text))
        if reply:
            variant["muse_reply"] = reply[-800:]
        if not found:
            raise RuntimeError(f"Muse không trả ảnh storyboard. Phản hồi Muse: {(reply or '')[-300:]}")
        suffix = Path(MuseClient._image_filename_for(found[0], 0)).suffix or ".png"
        path = await self._download(connection, "image", found[0], vdir / f"storyboard{suffix}")
        return self._use_storyboard(variant, Path(path), vdir)

    def _use_storyboard(self, variant: dict[str, Any], path: Path, vdir: Path) -> list[Path]:
        keys = variant.get("storyboard_frames") or expected_keys(variant["image_target"])
        img_dir = vdir / "images"
        shutil.rmtree(img_dir, ignore_errors=True)
        panels = split_storyboard(path, len(keys), img_dir, keys)
        variant["storyboard"] = file_url(path)
        variant["images"] = [{"url": file_url(p), "label": f"Ô {i + 1}", "key": k} for i, (p, k) in enumerate(zip(panels, keys))]
        self.log(variant, f"Đã cắt storyboard thành {len(panels)} ảnh cảnh")
        self.save()
        return panels

    def _product_refs(self, product: dict[str, Any], refs_dir: Path) -> list[Path]:
        """First N product photos, shrunk, as Muse reference images."""
        photos = self.manager.products.image_paths(product["name"])
        shutil.rmtree(refs_dir, ignore_errors=True)
        return [
            shrink_copy(path, refs_dir / f"ref_{i + 1:02d}.jpg", max_dim=1600)
            for i, path in enumerate(photos[: self.settings["muse_max_input_images"]])
        ]

    @staticmethod
    def _ordered(saved: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Scene order by label when every image has one, else arrival order."""
        if saved and all(item["key"] for item in saved):
            return sorted(saved, key=lambda item: key_order(item["key"]))
        return list(saved)



# ---------------------------------------------------------------- all tasks

class TaskManager:
    def __init__(self, database: Database | None = None, products: ProductStore | None = None,
                 library: Library | None = None) -> None:
        self.database = database or Database()
        self.products = products or ProductStore(self.database)
        self.library = library or Library(self.database)
        self.pool = AccountPool()
        self.runners: dict[str, TaskRunner] = {}
        self.ref_jobs: dict[str, dict[str, Any]] = {}  # product -> Muse reference-sheet job
        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        self._mark_interrupted()
        self.library.backfill_from_tasks(self._load_all())
        self._fill_display_names()

    def _fill_display_names(self) -> None:
        """Once: products made before the database get the name VideoScript read off their packaging."""
        if self.database.meta("display_names_filled"):
            return
        self.products.sync()
        with self.database.connect() as db:
            rows = db.execute("SELECT product, product_name FROM videos WHERE removed = 0 AND product_name != product "
                              "AND product_name IS NOT NULL ORDER BY created_at").fetchall()
        for row in rows:
            self.products.fill_display_name(row["product"], row["product_name"])
        self.database.set_meta("display_names_filled", now())

    # ---- persistence
    def _load(self, task_id: str) -> dict[str, Any] | None:
        with self.database.connect() as db:
            row = db.execute("SELECT data, created_by FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if row is None:
            return None
        run = json.loads(row["data"])
        run["created_by"] = row["created_by"]
        return run

    def _load_all(self) -> list[dict[str, Any]]:
        with self.database.connect() as db:
            rows = db.execute("SELECT data FROM tasks").fetchall()
        return [json.loads(row[0]) for row in rows]

    def _mark_interrupted(self) -> None:
        """Tasks that were running when the server stopped."""
        with self.database.connect() as db:
            ids = [row[0] for row in db.execute("SELECT id FROM tasks WHERE status = 'running'")]
        for task_id in ids:
            run = self._load(task_id)
            if run is None:
                continue
            interrupt(run, "Bị gián đoạn khi tắt server")
            run["status"] = "stopped"
            with self.database.connect() as db:
                write_task(db, run)

    def _finished(self, runner: TaskRunner) -> None:
        if self.runners.get(runner.run["id"]) is runner:
            del self.runners[runner.run["id"]]
        if runner.run.get("status") == "finished" and any(
                v["stage"] == "queued" for p in runner.run["products"] for v in p["variants"]):
            # A storyboard arrived just as the task was finishing: carry on with it.
            again = TaskRunner(self, runner.run)
            self.runners[runner.run["id"]] = again
            again.start(runner.settings)

    def upload_storyboard(self, task_id: str, variant_id: str, data: bytes, settings: dict[str, Any]) -> dict[str, Any]:
        """A storyboard made outside (e.g. ChatGPT) for one video: cut it and make the video."""
        runner = self.runners.get(task_id)
        run = runner.run if runner is not None else self._load(task_id)
        if run is None:
            raise KeyError(task_id)
        found = next(((p, v) for p in run["products"] for v in p["variants"] if v["id"] == variant_id), None)
        if found is None:
            raise KeyError(variant_id)
        product, variant = found
        if variant["stage"] in ("images", "video", "voice", "queued"):
            raise RuntimeError("Video này đang được tạo, chờ xong rồi tải storyboard mới")
        try:
            with Image.open(io.BytesIO(data)) as image:
                image.verify()
                fmt = (image.format or "").upper()
        except Exception:
            raise ValueError("File tải lên không phải ảnh") from None
        ext = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp"}.get(fmt)
        if not ext:
            raise ValueError("Chỉ nhận ảnh JPG, PNG, WEBP")
        vdir = OUTPUT_DIR / run["id"] / safe_name(product["name"]) / f"v{variant['index']}"
        vdir.mkdir(parents=True, exist_ok=True)
        for old in vdir.glob("storyboard.*"):
            old.unlink()
        path = vdir / f"storyboard{ext}"
        path.write_bytes(data)
        helper = runner or TaskRunner(self, run)
        helper._use_storyboard(variant, path, vdir)
        variant.update(stage="queued", message="Đã có storyboard, chờ tạo video", error=None, video=None, videos=[])
        helper.log(variant, "Đã tải storyboard lên")
        if runner is None or not runner.running:
            runner = TaskRunner(self, run)
            self.runners[task_id] = runner
            runner.start(settings)
        else:
            runner.save()
        return self.get_task_slim(task_id)

    # ---- queries
    def list_tasks(self, limit: int = 30, offset: int = 0) -> dict[str, Any]:
        with self.database.connect() as db:
            total = db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
            rows = db.execute(
                "SELECT id, created_at, created_by, status, finished_at, products, summary FROM tasks "
                "ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?", (limit, offset)).fetchall()
        tasks = []
        for row in rows:
            item = dict(row)
            item["summary"] = json.loads(item["summary"] or "{}")
            item["products"] = [p for p in (item["products"] or "").split(",") if p]
            runner = self.runners.get(row["id"])
            item["running"] = bool(runner and runner.running)
            if item["running"]:
                item["summary"] = task_summary(runner.run)  # fresher than the saved copy
                item["status"] = "running"
            tasks.append(item)
        return {
            "tasks": tasks,
            "total": total,
            "running": sum(r.running for r in self.runners.values()),
            "account_usage": self.pool.usage(),
        }

    def get_task(self, task_id: str) -> dict[str, Any]:
        runner = self.runners.get(task_id)
        if runner is not None:
            return {"run": runner.run, "workers": runner.workers, "running": runner.running}
        run = self._load(task_id)
        if run is None:
            raise KeyError(task_id)
        return {"run": run, "workers": [], "running": False}

    def get_task_slim(self, task_id: str) -> dict[str, Any]:
        """The task for the dashboard's periodic refresh: without prompts and logs, which
        make up >90% of its size (a 72-video task: 1.7 MB -> ~130 KB). Those are fetched
        per video with get_variant when "Prompt & nhật ký" is opened."""
        task = self.get_task(task_id)
        return {**task, "run": slim_run(task["run"])}

    def get_variant(self, task_id: str, variant_id: str) -> dict[str, Any]:
        run = self.get_task(task_id)["run"]
        for product in run["products"]:
            for variant in product["variants"]:
                if variant["id"] == variant_id:
                    return {k: variant.get(k) for k in VARIANT_HEAVY_FIELDS}
        raise KeyError(variant_id)

    # ---- control
    def _new_id(self) -> str:
        base = datetime.now().strftime("%Y%m%d-%H%M%S")
        task_id, counter = base, 2
        with self.database.connect() as db:
            while task_id in self.runners or db.execute("SELECT 1 FROM tasks WHERE id = ?", (task_id,)).fetchone() \
                    or (OUTPUT_DIR / task_id).exists():
                task_id = f"{base}-{counter}"
                counter += 1
        return task_id

    def create(self, settings: dict[str, Any], product_names: list[str], user: str | None) -> dict[str, Any]:
        available = {p["name"] for p in self.products.list() if p["image_count"]}
        names = [name for name in product_names if name in available]
        if not names:
            raise ValueError("Không có sản phẩm hợp lệ (sản phẩm phải có ảnh)")
        run = {
            "id": self._new_id(),
            "created_at": now(),
            "created_by": user,
            "status": "running",
            "products": [
                {
                    "id": uuid.uuid4().hex[:10],
                    "name": name,
                    "stage": "script_queued",
                    "message": "Chờ tạo kịch bản",
                    "variants": [],
                    "logs": [],
                }
                for name in names
            ],
        }
        runner = TaskRunner(self, run)
        self.runners[run["id"]] = runner
        runner.start(settings)
        return self.get_task(run["id"])

    def retry(self, task_id: str, settings: dict[str, Any]) -> dict[str, Any]:
        runner = self.runners.get(task_id)
        if runner is not None and runner.running:
            raise RuntimeError("Task đang chạy")
        run = self._load(task_id)
        if run is None:
            raise KeyError(task_id)
        count = 0
        for product in run["products"]:
            if not product["variants"]:
                if product["stage"] != "done":
                    product.update(stage="script_queued", message="Chờ tạo lại kịch bản")
                    count += 1
                continue
            for variant in product["variants"]:
                if variant["stage"] in ("failed", "stopped"):
                    variant.update(stage="queued", message="Chờ chạy lại", error=None)
                    count += 1
        if not count:
            raise ValueError("Không có mục lỗi / bị dừng để chạy lại")
        runner = TaskRunner(self, run)
        self.runners[task_id] = runner
        runner.start(settings)
        return self.get_task(task_id)

    # ---- product reference sheet made by Muse (one image: packaging front + side + contents)
    def reference_job(self, slug: str) -> dict[str, Any]:
        return dict(self.ref_jobs.get(slug) or {"status": "idle"})

    def start_reference_sheet(self, slug: str, vi: bool = True, contents: str = "auto") -> dict[str, Any]:
        if (self.ref_jobs.get(slug) or {}).get("status") == "running":
            raise RuntimeError("Muse đang tạo ảnh tham chiếu cho sản phẩm này")
        photos = self.products.image_paths(slug)
        if not photos:
            raise ValueError("Sản phẩm chưa có ảnh")
        prompt = self.products.reference_prompt(slug, vi, contents)
        self.ref_jobs[slug] = {"status": "running", "message": "Chờ tài khoản Muse rảnh", "started_at": now()}
        asyncio.create_task(self._reference_sheet(slug, photos, prompt))
        return self.reference_job(slug)

    async def _reference_sheet(self, slug: str, photos: list[Path], prompt: str) -> None:
        job = self.ref_jobs[slug]
        account = connection = None
        try:
            account = await self.pool.acquire()
            connection = MuseConnection(Path(account["state_dir"]))
            job["message"] = f"Muse ({account['label']}) đang vẽ ảnh tham chiếu…"
            send_dir = OUTPUT_DIR / "_reference" / safe_name(slug)
            shutil.rmtree(send_dir, ignore_errors=True)
            refs = [shrink_copy(p, send_dir / f"ref_{i + 1:02d}.jpg", max_dim=1600) for i, p in enumerate(photos[:6])]
            settings = load_settings()
            found, reply = await send_and_collect_images(
                connection, session_id=str(uuid.uuid4()), prompt=prompt, attachments=refs, known=set(), need=1,
                timeout=settings["image_round_timeout"], idle_seconds=settings["image_idle_seconds"],
                on_progress=lambda count, text: None, on_issue=None)
            if not found:
                raise RuntimeError(f"Muse không trả ảnh. Phản hồi: {(reply or '')[-200:]}")
            suffix = Path(MuseClient._image_filename_for(found[0], 0)).suffix or ".png"
            folder = self.products.folder(slug)
            target = folder / f"ref_sheet_{datetime.now():%Y%m%d-%H%M%S}{suffix}"
            await TaskRunner._download(connection, "image", found[0], target)
            self.products.set_main(slug, target.name)
            job.update(status="done", message="Đã tạo ảnh tham chiếu và đặt làm ★ — kiểm tra lại nhãn cho đúng ảnh thật",
                       file=target.name)
        except Exception as exc:
            job.update(status="failed", message=f"Lỗi: {exc}")
        finally:
            if connection is not None:
                await connection.reset()
            if account is not None:
                await self.pool.release(account["id"])

    def regenerate(self, item: dict[str, Any], engine: str, redo_images: bool,
                   settings: dict[str, Any], user: str | None) -> dict[str, Any]:
        """New task that remakes one library video with Muse or Dola, reusing its script
        (and its images unless they should be made again)."""
        if engine not in ("muse", "dola"):
            raise ValueError("Chỉ tạo lại bằng Muse hoặc Dola")
        run_id, _, variant_id = str(item.get("key") or "").partition(":")
        source = self.runners[run_id].run if run_id in self.runners else self._load(run_id)
        found = None
        for product in (source or {}).get("products", []):
            for variant in product["variants"]:
                if variant["id"] == variant_id:
                    found = (product, variant)
        if not found:
            raise ValueError("Không còn dữ liệu kịch bản của video này (task đã bị xoá)")
        product, variant = found
        task_id = self._new_id()
        old_dir = OUTPUT_DIR / run_id / safe_name(product["name"]) / f"v{variant['index']}"
        new_dir = OUTPUT_DIR / task_id / safe_name(product["name"]) / f"v{variant['index']}"
        new_dir.mkdir(parents=True, exist_ok=True)
        if (old_dir / "script.json").is_file():
            shutil.copy2(old_dir / "script.json", new_dir / "script.json")
        images = []
        storyboard_url = None
        scenes = product.get("image_source") != "product"
        if scenes and not redo_images:
            # Keep the images already made: copied so the new task stands on its own.
            for image in variant.get("images") or []:
                src = old_dir / "images" / Path(image["url"]).name
                if src.is_file():
                    (new_dir / "images").mkdir(exist_ok=True)
                    dst = Path(shutil.copy2(src, new_dir / "images" / src.name))
                    images.append({**image, "url": file_url(dst)})
            if variant.get("storyboard") and (old_dir / Path(variant["storyboard"]).name).is_file():
                storyboard_url = file_url(Path(shutil.copy2(old_dir / Path(variant["storyboard"]).name,
                                                            new_dir / Path(variant["storyboard"]).name)))
        new_variant = {
            **{k: variant.get(k) for k in ("index", "title", "concept", "caption", "hashtags", "image_target",
                                           "image_prompt", "video_prompt", "dola_prompt", "script_seconds",
                                           "storyboard_prompt", "storyboard_frames", "voiceover")},
            "storyboard": storyboard_url,
            "id": uuid.uuid4().hex[:10],
            "engine": engine,
            "regenerated_from": item["id"],
            "stage": ("need_storyboard" if product.get("image_source") == "storyboard_manual" and not images
                      else "queued"),
            "message": ("Tải storyboard mới lên để tạo lại" if product.get("image_source") == "storyboard_manual"
                        and not images else "Chờ tạo lại"),
            "images": images,
            "image_rounds": 0,
            "video": None,
            "session_id": None,
            "worker": None,
            "account_label": None,
            "error": None,
            "logs": [],
        }
        if not new_variant.get("script_seconds"):
            new_variant["script_seconds"] = (source.get("mode") or {}).get("duration") or settings["vs_video_duration"]
        what = ("ảnh + video" if scenes and redo_images else "video") + (" bằng Dola" if engine == "dola" else " bằng Muse")
        run = {
            "id": task_id,
            "created_at": now(),
            "created_by": user,
            "status": "running",
            "regenerate_of": item["id"],
            "products": [{
                "id": uuid.uuid4().hex[:10],
                "name": product["name"],
                "product_name": product.get("product_name"),
                "image_source": product.get("image_source"),
                "scripts_url": product.get("scripts_url"),
                "stage": "scripted",
                "message": f"Tạo lại {what}: KB{variant['index']} của task {run_id}",
                "variants": [new_variant],
                "logs": [],
            }],
        }
        runner = TaskRunner(self, run)
        self.runners[task_id] = runner
        # The regenerated video keeps the original script's image source and length.
        runner.start({**settings, "video_engine": engine, "threads": 1,
                      "skip_images": product.get("image_source") == "product",
                      "image_mode": product.get("image_source") or "scenes"})
        return self.get_task(task_id)

    async def stop(self, task_id: str) -> dict[str, Any]:
        runner = self.runners.get(task_id)
        if runner is not None:
            await runner.stop()
        return self.get_task(task_id)

    async def stop_all(self) -> None:
        await asyncio.gather(*(runner.stop() for runner in list(self.runners.values())))

    def delete(self, task_id: str) -> None:
        """Removes the task from the history; its videos and files are kept."""
        runner = self.runners.get(task_id)
        if runner is not None and runner.running:
            raise RuntimeError("Dừng task trước khi xoá")
        with self.database.connect() as db:
            if not db.execute("DELETE FROM tasks WHERE id = ?", (task_id,)).rowcount:
                raise KeyError(task_id)
        self.runners.pop(task_id, None)

    # ---- helpers for the UI
    def random_products(self, count: int) -> list[str]:
        names = [p["name"] for p in self.products.list() if p["image_count"]]
        return random.sample(names, min(max(1, count), len(names)))
