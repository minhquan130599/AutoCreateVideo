from __future__ import annotations

import base64
import io
from pathlib import Path

from PIL import Image

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}


PREFERRED_PREFIXES = ("ref", "main")


def list_images(folder: Path) -> list[Path]:
    """Product photos; files named ref*/main* (the clearest product shots) come first,
    since only the first few are sent to VideoScript / Muse."""
    return sorted(
        (p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_SUFFIXES),
        key=lambda p: (not p.name.lower().startswith(PREFERRED_PREFIXES), p.name.lower()),
    )


def _edge_band(gray: Image.Image, from_bottom: bool, limit: float) -> int:
    """Rows of near-black (UI bar / letterbox) at one edge of a small grayscale copy."""
    width, height = gray.size
    px = gray.load()
    band = 0     # rows from the edge up to the last bar row
    gap = 0      # current run of non-bar rows (status-bar text, navigation pill)
    for i in range(int(height * limit)):
        y = height - 1 - i if from_bottom else i
        # A "bar" row is mostly near-black; text or a pill inside the bar is allowed
        # as a short run of other rows, but the bar must start right at the edge.
        if sum(px[x, y] < 20 for x in range(width)) >= width * 0.85:
            band, gap = i + 1, 0
        else:
            gap += 1
            if band == 0 or gap > height * 0.06:  # e.g. a "find similar" button in the bar
                break
    return band


def trim_phone_ui(image: Image.Image) -> Image.Image:
    """Cut black bars and, on phone screenshots, the status bar and navigation bar.
    Muse copied them into the videos (black bars, "19:39" status bar) even when told not to."""
    width, height = image.size
    gray = image.convert("L").resize((48, 600), Image.Resampling.NEAREST)  # no blur: keep bars crisp
    top = _edge_band(gray, False, 0.45) / 600
    bottom = _edge_band(gray, True, 0.45) / 600
    if top < 0.02 and bottom < 0.02:
        return image
    if height / width >= 1.9 and bottom >= 0.02:
        # Phone screenshot (tall, black navigation bar at the bottom): the status bar sits on top.
        top = max(top, 0.042)
    box = (0, int(height * top), width, height - int(height * bottom))
    if box[3] - box[1] < height * 0.3:
        return image  # mostly dark picture, not bars: keep it whole
    return image.crop(box)


def shrink_to_jpeg(source: Path, max_dim: int = 1280, quality: int = 86) -> bytes:
    """Re-encode an image as a compact JPEG so several fit in one Muse message."""
    with Image.open(source) as image:
        image.load()
        image = trim_phone_ui(image)
        image.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
        if image.mode not in ("RGB", "L"):
            background = Image.new("RGB", image.size, (255, 255, 255))
            rgba = image.convert("RGBA")
            background.paste(rgba, mask=rgba.split()[-1])
            image = background
        out = io.BytesIO()
        image.convert("RGB").save(out, format="JPEG", quality=quality, optimize=True)
        return out.getvalue()


def shrink_copy(source: Path, target: Path, max_dim: int = 1280) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(shrink_to_jpeg(source, max_dim=max_dim))
    return target


def data_url(source: Path, max_dim: int = 1600) -> str:
    return "data:image/jpeg;base64," + base64.b64encode(
        shrink_to_jpeg(source, max_dim=max_dim)
    ).decode("ascii")
