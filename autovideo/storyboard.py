"""Storyboard: one image holding every scene frame in a grid (cols x 2 rows), cut into panels.

An image model keeps the packaging identical across panels it draws together, which
separate images do not; the panels then serve as the scene images (1A, 1B, 2, 3, ...).
"""
from __future__ import annotations

import math
from pathlib import Path

from PIL import Image

WHITE = 232  # gutters are white / near-white


def grid_shape(count: int) -> tuple[int, int]:
    """(columns, rows) VideoScript asks for: 2 rows, as many columns as needed."""
    return max(1, math.ceil(count / 2)), 2 if count > 1 else 1


def _whiteness(gray: Image.Image, axis: str) -> list[float]:
    """Share of near-white pixels per column (axis='x') or per row (axis='y')."""
    w, h = gray.size
    px = gray.load()
    if axis == "x":
        step = max(1, h // 300)
        return [sum(px[x, y] >= WHITE for y in range(0, h, step)) / len(range(0, h, step)) for x in range(w)]
    step = max(1, w // 300)
    return [sum(px[x, y] >= WHITE for x in range(0, w, step)) / len(range(0, w, step)) for y in range(h)]


def _cuts(profile: list[float], parts: int) -> list[int]:
    """Positions of the parts-1 gutters: the whitest run near each expected boundary,
    else the even split (the model did not draw clear gutters)."""
    size = len(profile)
    cuts = []
    for k in range(1, parts):
        expected = size * k // parts
        window = max(4, size // (parts * 5))
        lo, hi = max(1, expected - window), min(size - 1, expected + window)
        best = max(range(lo, hi), key=lambda i: profile[i])
        if profile[best] >= 0.8:
            # middle of the white run around best
            a = b = best
            while a > lo and profile[a - 1] >= 0.8:
                a -= 1
            while b < hi - 1 and profile[b + 1] >= 0.8:
                b += 1
            cuts.append((a + b) // 2)
        else:
            cuts.append(expected)
    return cuts


def _gutters(profile: list[float]) -> list[int]:
    """Centers of the white runs crossing the whole image (gutters), away from the edges."""
    size = len(profile)
    runs, start = [], None
    for i, v in enumerate(profile + [0.0]):
        if v >= 0.8 and start is None:
            start = i
        elif v < 0.8 and start is not None:
            if i - start >= 2 and start > size * 0.08 and i < size * 0.92:
                runs.append((start + i) // 2)
            start = None
    return runs


def _trim_white(cell: Image.Image) -> Image.Image:
    """Remove white gutter remains around a panel."""
    gray = cell.convert("L")
    cols, rows = _whiteness(gray, "x"), _whiteness(gray, "y")
    left = next((i for i, v in enumerate(cols) if v < 0.9), 0)
    right = len(cols) - next((i for i, v in enumerate(reversed(cols)) if v < 0.9), 0)
    top = next((i for i, v in enumerate(rows) if v < 0.9), 0)
    bottom = len(rows) - next((i for i, v in enumerate(reversed(rows)) if v < 0.9), 0)
    if right - left < cell.width * 0.5 or bottom - top < cell.height * 0.5:
        return cell  # mostly white panel: leave it
    return cell.crop((left, top, right, bottom))


def split_storyboard(path: Path, count: int, out_dir: Path, keys: list[str]) -> list[Path]:
    """Cut the storyboard into `count` panel files named after `keys` (1A, 1B, 2, ...)."""
    cols, rows = grid_shape(count)
    with Image.open(path) as image:
        image = image.convert("RGB")
        gray = image.convert("L")
        # outer white margin
        xs, ys = _whiteness(gray, "x"), _whiteness(gray, "y")
        x0 = next((i for i, v in enumerate(xs) if v < 0.95), 0)
        x1 = len(xs) - next((i for i, v in enumerate(reversed(xs)) if v < 0.95), 0)
        y0 = next((i for i, v in enumerate(ys) if v < 0.95), 0)
        y1 = len(ys) - next((i for i, v in enumerate(reversed(ys)) if v < 0.95), 0)
        inner = image.crop((x0, y0, x1, y1))
        ig = inner.convert("L")
        px, py = _whiteness(ig, "x"), _whiteness(ig, "y")
        gx, gy = _gutters(px), _gutters(py)
        if count <= (len(gx) + 1) * (len(gy) + 1) <= count + 1 and (gx or gy):
            # The image tool chose its own layout (e.g. 2 columns x 3 rows): follow its gutters.
            cols = len(gx) + 1
            xcuts, ycuts = [0, *gx, inner.width], [0, *gy, inner.height]
        else:
            xcuts = [0, *_cuts(px, cols), inner.width]
            ycuts = [0, *_cuts(py, rows), inner.height]
        out_dir.mkdir(parents=True, exist_ok=True)
        panels = []
        for index in range(count):
            r, c = divmod(index, cols)
            cell = inner.crop((xcuts[c], ycuts[r], xcuts[c + 1], ycuts[r + 1]))
            cell = _trim_white(cell)
            target = out_dir / f"img_{keys[index]}_sb.jpg"
            cell.save(target, quality=93)
            panels.append(target)
    return panels


def storyboard_video_note(keys: list[str], vi: bool = True) -> str:
    """Put before a scene-image Muse prompt when the attachments are the cut panels + the whole storyboard."""
    n = len(keys)
    mapping = ", ".join(f"ảnh số {i + 1} = Ảnh {k}" if vi else f"image {i + 1} = Image {k}" for i, k in enumerate(keys))
    if vi:
        return (f"Ảnh đính kèm số 1–{n} là các ô đã cắt sẵn từ storyboard ({mapping}); ảnh số {n + 1} là cả tấm storyboard "
                "để đối chiếu. Mỗi lượt tạo video đều gửi kèm TẤT CẢ các ảnh này; ô của cảnh nào làm khung hình mở đầu "
                "cảnh đó. Giữ y hệt bao bì và sản phẩm như trong các ô (không vẽ lại nhãn, không thêm nhãn khác); "
                "mô tả chữ khác ảnh (màu, kết cấu, hình dạng) thì làm theo ảnh. "
                "Video xuất toàn khung 9:16, không hiện lưới, viền trắng hay nhiều ô cùng lúc.")
    return (f"Attachments 1–{n} are the panels cut from the storyboard ({mapping}); attachment {n + 1} is the whole "
            "storyboard for reference. Every video generation includes ALL these images; each scene opens on its panel. "
            "Keep the packaging and product exactly as in the panels (no redrawn or extra labels); if the text differs "
            "from the images (color, texture, shape), follow the images. Output a full-frame "
            "9:16 video, never showing the grid, white gutters or several panels at once.")
