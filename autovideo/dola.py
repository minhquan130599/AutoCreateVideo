"""Video generation through dola-render-gateway (Seedance), as an alternative to Muse.

The gateway exposes an OpenAI-style API: POST /v1/videos/generations queues a task,
GET /v1/videos/<id> reports queued / processing / completed / failed, and the finished
file is served under /videos/<name>. Reference images are sent as data URLs.
"""
from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any, Callable

import httpx

from .images import data_url

POLL_SECONDS = 10
FINAL_OK = {"completed", "succeeded", "success"}
FINAL_BAD = {"failed", "cancelled", "canceled", "error"}


class DolaError(RuntimeError):
    pass


def dola_rules(from_product: bool, vi: bool = True) -> str:
    """Rules added after the script's shot list (the same ones Muse gets)."""
    if vi:
        refs = ("Các ảnh đính kèm là ảnh chụp sản phẩm THẬT: giữ y hệt bao bì, nhãn, màu sắc, hình dạng và phần bên trong; "
                "chỉ lấy sản phẩm, không chép nền, viền đen hay giao diện điện thoại của ảnh; mô tả chữ khác ảnh "
                "(màu, kết cấu) thì làm theo ảnh."
                if from_product else
                "Các ảnh đính kèm là khung hình mở đầu của từng cảnh theo đúng thứ tự (1A, 1B, 2, 3…): bám theo bố cục, "
                "bối cảnh và giữ y hệt sản phẩm trong ảnh.")
        return "\n".join([
            refs,
            "Bao bì chỉ có MỘT mẫu duy nhất, sao chép đúng ảnh bao bì (ảnh đầu tiên): cùng hình dạng, màu nắp/miệng túi, "
            "màu nhãn, bố cục, logo; không thiết kế lại, không tự viết chữ mới, không đổi giữa các cảnh; mọi gói giống hệt "
            "nhau. Nhãn ở khoảng cách vừa, không cận sát chữ. Bao bì trong ảnh không có nhãn thì giữ trơn, không tự thêm nhãn.",
            "Ánh sáng sáng rõ, sản phẩm luôn đúng màu thật; video toàn khung, không viền đen.",
            "Không lộ mặt người (chỉ bàn tay, cánh tay); không chữ trên màn hình, không mã QR, không mã vạch.",
            "Chuyển động chậm, mượt, đúng tốc độ thật; không vật nào tự xuất hiện, biến mất hay biến dạng.",
        ])
    refs = ("The attached images are photos of the REAL product: keep its packaging, label, colors, shape and contents "
            "exactly; take only the product, not their background, black bars or phone UI."
            if from_product else
            "The attached images are the opening frames of each shot in order (1A, 1B, 2, 3…): follow their layout and "
            "setting and keep the product exactly as shown.")
    return "\n".join([
        refs,
        "Exactly ONE packaging design, copied from the packaging photo (the first one): same shape, cap/zip color, label "
        "colors, layout and logo; no redesign, no new text, no change between shots; every pack identical. Label at a "
        "medium distance, never an extreme close-up of its text. Packaging with no label in the photos stays plain.",
        "Bright, clear lighting with the product in its true colors; full-frame video with no black bars.",
        "No visible faces (hands and arms only); no on-screen text, no QR codes, no barcodes.",
        "Slow, smooth, real-speed motion; nothing appears, vanishes or morphs.",
    ])


async def generate_video(
    settings: dict[str, Any],
    *,
    prompt: str,
    images: list[Path],
    duration: int,
    ratio: str,
    target: Path,
    on_status: Callable[[str], None] | None = None,
) -> Path:
    """Queue one Dola task, wait for it and download the video to `target`."""
    base = settings["dola_url"].rstrip("/")
    key = settings.get("dola_api_key") or ""
    if not key:
        raise DolaError("Chưa có API key Dola (tạo key trong dashboard Dola rồi nhập ở phần cài đặt)")
    headers = {"Authorization": f"Bearer {key}"}
    body = {
        "model": settings.get("dola_model") or "seedance-2.0",
        "prompt": prompt,
        "ratio": ratio,
        "duration": duration,
        "reference_images": [data_url(path, max_dim=1280) for path in images],
    }
    deadline = time.monotonic() + settings["dola_timeout"]
    async with httpx.AsyncClient(timeout=httpx.Timeout(60, read=120)) as client:
        try:
            response = await client.post(f"{base}/v1/videos/generations", json=body, headers=headers)
        except httpx.HTTPError as exc:
            raise ConnectionError(f"Không kết nối được Dola tại {base}: {exc}") from exc
        data = _json(response)
        if response.status_code >= 400 or not data.get("id"):
            raise DolaError(f"Dola từ chối tạo video (HTTP {response.status_code}): {data.get('detail') or data}")
        task_id = data["id"]
        if on_status:
            on_status(f"Dola đã nhận task {task_id}, đang chờ tạo video")
        status, last = "", ""
        while time.monotonic() < deadline:
            await asyncio.sleep(POLL_SECONDS)
            try:
                response = await client.get(f"{base}/v1/videos/{task_id}", headers=headers)
            except httpx.HTTPError:
                continue  # gateway busy / restarting: keep polling until the deadline
            data = _json(response)
            if response.status_code == 404:
                raise DolaError(f"Dola không còn task {task_id}")
            status = str(data.get("status") or "").lower()
            if status != last and on_status:
                on_status(f"Dola: {status or '?'}")
                last = status
            if status in FINAL_BAD:
                raise DolaError(f"Dola báo lỗi: {data.get('error') or status}")
            if status in FINAL_OK and data.get("video_url"):
                await _download(client, base, data["video_url"], target, headers)
                return target
        raise TimeoutError(f"Dola chưa xong sau {settings['dola_timeout']}s (trạng thái cuối: {status or '?'})")


def _json(response: httpx.Response) -> dict[str, Any]:
    try:
        data = response.json()
    except ValueError:
        return {"detail": response.text[:300]}
    return data if isinstance(data, dict) else {"detail": data}


async def _download(client: httpx.AsyncClient, base: str, video_url: str, target: Path, headers: dict) -> None:
    # The gateway's public link may point to an old tunnel address: fetch the file from
    # the gateway we are talking to.
    url = f"{base}/videos/{video_url.rsplit('/videos/', 1)[-1]}" if "/videos/" in video_url else video_url
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(".part")
    async with client.stream("GET", url, headers=headers, timeout=httpx.Timeout(60, read=300)) as response:
        if response.status_code >= 400:
            raise DolaError(f"Không tải được video Dola (HTTP {response.status_code})")
        with temp.open("wb") as handle:
            async for chunk in response.aiter_bytes(1 << 16):
                handle.write(chunk)
    temp.replace(target)
