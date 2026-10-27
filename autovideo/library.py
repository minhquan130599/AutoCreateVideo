"""Video library: every finished video with its caption, hashtags and posting status.

Stored in the videos table of autovideo.db, apart from the tasks, so a video stays in
the library after new tasks start, and removing it from the library never touches
the video file on disk. Videos marked as faulty go to the error_reports table and to
error log files (per day and per code version) with everything needed to track them down.
"""
from __future__ import annotations

import json
import re
import threading
import uuid
from pathlib import Path
from typing import Any

from .config import APP_ROOT, OUTPUT_DIR
from .db import Database, dumps, insert_video, now, video_row
from .versions import version_label

ERROR_LOG_DIR = APP_ROOT / "logs" / "errors"

# status id -> label shown in the dashboard
STATUSES = {
    "not_posted": "Chưa đăng",
    "pending": "Chờ đăng",
    "posted": "Đã đăng",
    "error": "Video lỗi",
    "skipped": "Không dùng",
}
DEFAULT_STATUS = "pending"
MAX_REASON_LENGTH = 1000


def _relative(path: Path) -> str:
    try:
        return path.relative_to(APP_ROOT).as_posix()
    except ValueError:
        return str(path)


class Library:
    def __init__(self, database: Database, error_dir: Path | None = None) -> None:
        self.database = database
        self.error_dir = error_dir or ERROR_LOG_DIR
        self._log_lock = threading.Lock()

    # ---- queries
    def list(self) -> list[dict[str, Any]]:
        with self.database.connect() as db:
            rows = db.execute("SELECT * FROM videos WHERE removed = 0 ORDER BY created_at DESC").fetchall()
        items = [video_row(row) for row in rows]
        for item in items:
            item["status_label"] = STATUSES.get(item["status"], item["status"])
            item["file_exists"] = self.file_path(item).is_file()
        return items

    def get(self, item_id: str) -> dict[str, Any]:
        with self.database.connect() as db:
            row = db.execute("SELECT * FROM videos WHERE id = ? AND removed = 0", (item_id,)).fetchone()
        if row is None:
            raise KeyError(item_id)
        return video_row(row)

    @staticmethod
    def file_path(item: dict[str, Any]) -> Path:
        return OUTPUT_DIR / str(item.get("video_url") or "").removeprefix("/files/")

    # ---- changes
    def add_from_variant(self, run: dict[str, Any], product: dict[str, Any], variant: dict[str, Any]) -> dict[str, Any] | None:
        """Add a finished video (idempotent: one entry per task + variant)."""
        if not variant.get("video"):
            return None
        run_id = run["id"]
        key = f"{run_id}:{variant['id']}"
        trace = {
            # Everything needed to find out later how this video was made.
            "session_id": variant.get("session_id"),
            "versions": run.get("versions"),
            "mode": run.get("mode"),
            "image_source": product.get("image_source"),
            "script_path": f"output/{run_id}/{_safe(product['name'])}/v{variant.get('index')}/script.json",
            "run_created_at": run.get("created_at"),
            "created_by": run.get("created_by"),
        }
        with self.database.connect() as db:
            row = db.execute("SELECT * FROM videos WHERE key = ?", (key,)).fetchone()
            if row is not None:
                if row["removed"]:
                    return None
                existing = video_row(row)
                # Keep the user's status; refresh what the task knows best.
                changes = {
                    "video_url": variant["video"],
                    "caption": variant.get("caption") or existing.get("caption") or "",
                    "hashtags": dumps(variant.get("hashtags") or existing.get("hashtags") or []),
                    **{k: (dumps(v) if k in ("versions", "mode") else v)
                       for k, v in trace.items() if v and not existing.get(k)},
                }
                db.execute(f"UPDATE videos SET {', '.join(f'{k} = ?' for k in changes)} WHERE id = ?",
                           [*changes.values(), existing["id"]])
                return {**existing, **changes}
            finished = variant.get("finished_at") or now()
            item = {
                "id": uuid.uuid4().hex[:12],
                "key": key,
                "run_id": run_id,
                "date": finished[:10],
                "created_at": finished,
                "product": product["name"],
                "product_name": product.get("product_name") or product["name"],
                "variant_index": variant.get("index"),
                "title": variant.get("title") or "",
                "concept": variant.get("concept") or "",
                "caption": variant.get("caption") or "",
                "hashtags": list(variant.get("hashtags") or []),
                "video_url": variant["video"],
                "account": variant.get("account_label"),
                **trace,
                "status": DEFAULT_STATUS,
                "status_changed_at": finished,
                "downloads": 0,
            }
            insert_video(db, item)
            return item

    def update(self, item_id: str, user: str = "", **changes: Any) -> dict[str, Any]:
        reason = (changes.pop("error_reason", None) or "").strip()[:MAX_REASON_LENGTH]
        with self.database.connect() as db:
            row = db.execute("SELECT * FROM videos WHERE id = ? AND removed = 0", (item_id,)).fetchone()
            if row is None:
                raise KeyError(item_id)
            item = video_row(row)
            status = changes.get("status") or item["status"]
            if status not in STATUSES:
                raise ValueError("Trạng thái không hợp lệ")
            updates: dict[str, Any] = {}
            report_error = False
            if status == "error" and (item["status"] != "error" or reason):
                # Marking a video as faulty (or updating the reason) needs a reason.
                if not reason:
                    raise ValueError("Hãy nhập lý do video lỗi")
                updates.update(error_reason=reason, error_at=now(), error_by=user or None)
                report_error = True
            if status != item["status"]:
                updates.update(status=status, status_changed_at=now())
            if changes.get("caption") is not None:
                updates["caption"] = changes["caption"]
            if changes.get("hashtags") is not None:
                updates["hashtags"] = dumps(list(changes["hashtags"]))
            if updates:
                db.execute(f"UPDATE videos SET {', '.join(f'{k} = ?' for k in updates)} WHERE id = ?",
                           [*updates.values(), item_id])
                item = video_row(db.execute("SELECT * FROM videos WHERE id = ?", (item_id,)).fetchone())
            if report_error:
                db.execute("INSERT INTO error_reports (video_id, reported_at, reported_by, reason, details) "
                           "VALUES (?, ?, ?, ?, ?)",
                           (item_id, item["error_at"], item["error_by"], reason, dumps(self._error_record(item))))
        if report_error:
            self._write_error_log(item)
        item["status_label"] = STATUSES.get(item["status"], item["status"])
        return item

    def set_video_url(self, item_id: str, video_url: str) -> dict[str, Any]:
        with self.database.connect() as db:
            if not db.execute("UPDATE videos SET video_url = ? WHERE id = ? AND removed = 0", (video_url, item_id)).rowcount:
                raise KeyError(item_id)
        item = self.get(item_id)
        item["status_label"] = STATUSES.get(item["status"], item["status"])
        item["file_exists"] = self.file_path(item).is_file()
        return item

    def record_download(self, item_id: str) -> None:
        with self.database.connect() as db:
            if not db.execute("UPDATE videos SET downloads = downloads + 1, last_download_at = ? "
                              "WHERE id = ? AND removed = 0", (now(), item_id)).rowcount:
                raise KeyError(item_id)

    def remove(self, item_id: str) -> None:
        # Kept as a removed row so the video never comes back from its task.
        with self.database.connect() as db:
            if not db.execute("UPDATE videos SET removed = 1 WHERE id = ? AND removed = 0", (item_id,)).rowcount:
                raise KeyError(item_id)

    def backfill_from_tasks(self, tasks: list[dict[str, Any]]) -> int:
        """Add finished videos of tasks that are not in the library yet."""
        with self.database.connect() as db:
            known = {row[0] for row in db.execute("SELECT key FROM videos WHERE key IS NOT NULL")}
        added = 0
        for run in tasks:
            for product in run.get("products", []):
                for variant in product.get("variants", []):
                    if variant.get("stage") != "done" or not variant.get("video"):
                        continue
                    if f"{run['id']}:{variant['id']}" not in known and self.add_from_variant(run, product, variant):
                        added += 1
        return added

    # ---- error log (per day + per code version)
    @staticmethod
    def _error_record(item: dict[str, Any]) -> dict[str, Any]:
        return {k: item.get(k) for k in (
            "error_at", "error_by", "error_reason", "id", "product", "product_name", "variant_index", "title",
            "video_url", "script_path", "run_id", "created_at", "created_by", "account", "session_id", "mode",
            "image_source", "versions",
        )}

    def _write_error_log(self, item: dict[str, Any]) -> None:
        mode = item.get("mode") or {}
        mode_text = ", ".join(filter(None, [
            "không tạo ảnh" if (mode.get("skip_images") or item.get("image_source") == "product") else
            ("có tạo ảnh" if mode or item.get("image_source") else ""),
            {"block": "theo khối 10s", "shot": "mỗi cảnh 1 lượt"}.get(mode.get("muse_mode"), ""),
            f"{mode['duration']}s" if mode.get("duration") else "",
            f"{mode['scenes']} cảnh" if mode.get("scenes") else "",
            f"model {mode['model']}" if mode.get("model") else "",
        ])) or "không rõ"
        lines = [
            f"==== {item['error_at'].replace('T', ' ')} · VIDEO LỖI ====",
            f"Người báo     : {item.get('error_by') or 'không rõ'}",
            f"Lý do         : {item['error_reason']}",
            f"Sản phẩm      : {item['product']} — {item.get('product_name') or ''}",
            f"Kịch bản      : KB{item.get('variant_index')} — {item.get('title') or ''}",
            f"File video    : {_relative(self.file_path(item))}",
            f"Kịch bản JSON : {item.get('script_path') or 'không rõ'}",
            f"Task          : {item.get('run_id')} (tạo bởi {item.get('created_by') or 'không rõ'}, "
            f"video xong lúc {(item.get('created_at') or '').replace('T', ' ')})",
            f"Tài khoản Muse: {item.get('account') or 'không rõ'}",
            f"Muse chat ID  : {item.get('session_id') or 'không rõ'}",
            f"Chế độ tạo    : {mode_text}",
            f"Phiên bản code: {version_label(item.get('versions'))}",
            f"Mã thư viện   : {item['id']}",
            "",
        ]
        text = "\n".join(lines) + "\n"
        record = json.dumps(self._error_record(item), ensure_ascii=False)
        day = item["error_at"][:10]
        versions = item.get("versions") or {}
        # e.g. "AutoCreateVideo-ff6bbca_VideoScript-d46262c-chua-commit.log"
        version = _safe("_".join(f"{k}-{v}" for k, v in versions.items()).replace("+chưa commit", "-chua-commit")) or "unknown"
        by_version = self.error_dir / "by-version"
        by_version.mkdir(parents=True, exist_ok=True)
        with self._log_lock:
            for path, content in (
                (self.error_dir / f"{day}.log", text),
                (self.error_dir / f"{day}.jsonl", record + "\n"),
                (by_version / f"{version}.log", text),
            ):
                with path.open("a", encoding="utf-8") as handle:
                    handle.write(content)

    def error_log(self, day: str) -> str:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
            raise ValueError("Ngày không hợp lệ")
        path = self.error_dir / f"{day}.log"
        return path.read_text(encoding="utf-8") if path.is_file() else ""

    def error_log_days(self) -> list[str]:
        if not self.error_dir.is_dir():
            return []
        return sorted((p.stem for p in self.error_dir.glob("*.log")), reverse=True)


def _safe(value: str) -> str:
    return re.sub(r"[^\w.-]+", "_", value, flags=re.UNICODE).strip("_")
