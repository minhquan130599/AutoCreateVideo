"""Products: name, notes and photo list in autovideo.db; the photo files themselves
stay in products/<slug>/.

Folders and photos copied in by hand are picked up automatically (sync), and
photos deleted by hand disappear from the list.
"""
from __future__ import annotations

import io
import json
import re
from pathlib import Path
from typing import Any

from PIL import Image

from .config import OUTPUT_DIR, load_settings
from .db import Database, now
from .images import IMAGE_SUFFIXES, PREFERRED_PREFIXES, list_images

SLUG_RE = re.compile(r"[^\w\- ]+", re.UNICODE)
MAX_IMAGE_BYTES = 15 * 1024 * 1024
MAX_TEXT = 2000


def make_slug(name: str) -> str:
    return SLUG_RE.sub("", name).strip().replace(" ", "_")[:60]


class ProductStore:
    def __init__(self, database: Database, root: Path | None = None) -> None:
        self.database = database
        self._root = root
        with database.connect() as db:
            columns = {row[1] for row in db.execute("PRAGMA table_info(products)")}
            if "packaging" not in columns:
                # The seller's own description of the packaging (+ contents): VideoScript uses it word
                # for word instead of guessing from photos (which merged a bag and a box into one).
                db.execute("ALTER TABLE products ADD COLUMN packaging TEXT NOT NULL DEFAULT ''")

    def root(self) -> Path:
        return self._root or Path(load_settings()["products_dir"])

    # ---- paths (never outside the products folder)
    def folder(self, slug: str, must_exist: bool = True) -> Path:
        root = self.root().resolve()
        folder = (root / slug).resolve()
        if folder.parent != root or not slug or slug.startswith("."):
            raise ValueError("Tên sản phẩm không hợp lệ")
        if must_exist and not folder.is_dir():
            raise KeyError(slug)
        return folder

    def image_file(self, slug: str, file: str) -> Path:
        folder = self.folder(slug)
        path = (folder / file).resolve()
        if path.parent != folder or path.suffix.lower() not in IMAGE_SUFFIXES or not path.is_file():
            raise KeyError(file)
        return path

    # ---- folder <-> database
    def _sync_one(self, db, folder: Path) -> int:
        row = db.execute("SELECT id FROM products WHERE slug = ?", (folder.name,)).fetchone()
        if row is None:
            product_id = db.execute("INSERT INTO products (slug, created_at) VALUES (?, ?)",
                                    (folder.name, now())).lastrowid
        else:
            product_id = row[0]
        on_disk = {p.name: p for p in list_images(folder)}
        known = {r[0] for r in db.execute("SELECT file FROM product_images WHERE product_id = ?", (product_id,))}
        for name in known - on_disk.keys():
            db.execute("DELETE FROM product_images WHERE product_id = ? AND file = ?", (product_id, name))
        for name in on_disk.keys() - known:
            db.execute("INSERT INTO product_images (product_id, file, size, created_at) VALUES (?, ?, ?, ?)",
                       (product_id, name, on_disk[name].stat().st_size, now()))
        if on_disk and not db.execute("SELECT 1 FROM product_images WHERE product_id = ? AND is_main = 1",
                                      (product_id,)).fetchone():
            # No main photo yet: a file named main*/ref* (older convention), else none.
            first = next((n for n in on_disk if n.lower().startswith(PREFERRED_PREFIXES)), None)
            if first:
                db.execute("UPDATE product_images SET is_main = 1 WHERE product_id = ? AND file = ?",
                           (product_id, first))
        return product_id

    def sync(self, slug: str | None = None) -> None:
        root = self.root()
        if not root.is_dir():
            return
        folders = [root / slug] if slug else sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith("."))
        with self.database.connect() as db:
            for folder in folders:
                if folder.is_dir():
                    self._sync_one(db, folder)

    # ---- queries
    def _images(self, db, product_id: int) -> list[dict[str, Any]]:
        rows = db.execute(
            "SELECT file, is_main, size FROM product_images WHERE product_id = ? "
            "ORDER BY is_main DESC, file COLLATE NOCASE", (product_id,)).fetchall()
        return [{"file": r["file"], "main": bool(r["is_main"]), "size": r["size"] or 0} for r in rows]

    def list(self) -> list[dict[str, Any]]:
        self.sync()
        root = self.root()
        with self.database.connect() as db:
            rows = db.execute("SELECT * FROM products ORDER BY slug COLLATE NOCASE").fetchall()
            products = []
            for row in rows:
                if not (root / row["slug"]).is_dir():
                    continue  # another products folder in the settings: keep the row, hide it
                images = self._images(db, row["id"])
                products.append(self._public(row, images))
        return products

    @staticmethod
    def _public(row, images: list[dict[str, Any]]) -> dict[str, Any]:
        slug = row["slug"]
        first = images[0] if images else None
        return {
            "name": slug,
            "display_name": row["display_name"] or "",
            "notes": row["notes"] or "",
            "packaging": row["packaging"] or "",
            "created_at": row["created_at"],
            "created_by": row["created_by"],
            "image_count": len(images),
            "has_main": any(img["main"] for img in images),  # the packaging photo, sent first
            # ?v= changes when the main photo changes, so the browser refetches it.
            "thumb": f"/api/products/{slug}/thumb?v={first['file']}-{first['size']}" if first else None,
        }

    def get(self, slug: str) -> dict[str, Any]:
        self.folder(slug)
        self.sync(slug)
        with self.database.connect() as db:
            row = db.execute("SELECT * FROM products WHERE slug = ?", (slug,)).fetchone()
            images = self._images(db, row["id"])
        product = self._public(row, images)
        product["images"] = [{**img, "url": f"/api/products/{slug}/images/{img['file']}"} for img in images]
        return product

    def image_paths(self, slug: str) -> list[Path]:
        """Photos in sending order: the main photo first."""
        folder = self.folder(slug)
        self.sync(slug)
        with self.database.connect() as db:
            row = db.execute("SELECT id FROM products WHERE slug = ?", (slug,)).fetchone()
            images = self._images(db, row["id"]) if row else []
        return [folder / img["file"] for img in images if (folder / img["file"]).is_file()]

    # ---- changes
    def create(self, name: str, display_name: str = "", notes: str = "", user: str | None = None) -> dict[str, Any]:
        slug = make_slug(name)
        if not slug or slug.startswith((".", "_")):
            raise ValueError("Tên sản phẩm chỉ gồm chữ, số, dấu gạch (-, _) và khoảng trắng")
        folder = self.folder(slug, must_exist=False)
        if folder.exists():
            raise FileExistsError(f"Sản phẩm \"{slug}\" đã tồn tại")
        folder.mkdir(parents=True)
        with self.database.connect() as db:
            db.execute(
                "INSERT INTO products (slug, display_name, notes, created_at, created_by, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(slug) DO UPDATE SET display_name = excluded.display_name, "
                "notes = excluded.notes, created_by = excluded.created_by, updated_at = excluded.updated_at",
                (slug, display_name.strip()[:200], notes.strip()[:MAX_TEXT], now(), user, now()))
        return self.get(slug)

    def update(self, slug: str, display_name: str | None = None, notes: str | None = None,
               packaging: str | None = None) -> dict[str, Any]:
        self.folder(slug)
        self.sync(slug)
        changes = {}
        if packaging is not None:
            changes["packaging"] = " ".join(packaging.split())[:1200]
        if display_name is not None:
            changes["display_name"] = display_name.strip()[:200]
        if notes is not None:
            changes["notes"] = notes.strip()[:MAX_TEXT]
        if changes:
            with self.database.connect() as db:
                db.execute(f"UPDATE products SET {', '.join(f'{k} = ?' for k in changes)}, updated_at = ? "
                           "WHERE slug = ?", [*changes.values(), now(), slug])
        return self.get(slug)

    def packaging(self, slug: str) -> str:
        with self.database.connect() as db:
            row = db.execute("SELECT packaging FROM products WHERE slug = ?", (slug,)).fetchone()
        return (row[0] or "") if row else ""

    def latest_analysis(self, slug: str) -> dict[str, Any]:
        """VideoScript's analysis of the product from its most recent scripts (contents, finished
        dish, right and wrong uses), or {} when no script was made yet."""
        files = sorted(OUTPUT_DIR.glob(f"*/{slug}/scripts.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        for path in files[:3]:
            try:
                analysis = (json.loads(path.read_text(encoding="utf-8")).get("data") or {}).get("product_analysis")
            except (OSError, ValueError):
                continue
            if isinstance(analysis, dict):
                return analysis
        return {}

    def reference_prompt(self, slug: str, vi: bool = True, contents: str = "auto") -> str:
        """Prompt for ONE vertical 9:16 reference sheet of the product, made from the real photos: every
        view the video tools need (packaging front, 3/4, back/side, opened) and what is inside —
        components laid out apart and/or the finished dish — all copied from the photos, no description.

        contents: "auto" | "components" | "finished" | "both"."""
        product = self.get(slug)
        analysis = self.latest_analysis(slug)
        name = product["display_name"] or analysis.get("product_name") or slug.replace("_", " ")
        text = lambda v: "; ".join(map(str, v)) if isinstance(v, list) else str(v or "")  # noqa: E731
        clean = lambda v: v.strip().rstrip(".; ")  # noqa: E731
        dish = clean(text(analysis.get("main_ingredient_or_dish")))
        use = clean(text(analysis.get("intended_use")))
        # Only the names of look-alikes ("Tôm khô hoặc khô mực: ..." -> "Tôm khô hoặc khô mực").
        confuse = [clean(str(x).split(":")[0]) for x in (analysis.get("not_to_confuse_with") or [])][:4]
        if contents not in ("components", "finished", "both"):
            # Ready-to-eat products: the contents themselves are the finished product.
            ready = re.search(r"sẵn ăn|ăn trực tiếp|không cần chế biến|ready[- ]to[- ]eat|eat (it )?straight", f"{use} {dish}", re.I)
            contents = "components" if ready or not dish else "both"
        show_components = contents in ("components", "both")
        show_finished = contents in ("finished", "both") and bool(dish or use)

        if vi:
            bottom = []
            if show_components:
                bottom.append("phần sản phẩm bên trong đổ ra trên nền trắng: mỗi loại thành phần xếp TÁCH RIÊNG một nhúm nhỏ "
                              "(chỉ một loại thì một nhúm gọn), kèm một miếng/viên cận cảnh macro thấy rõ bề mặt; đúng số loại, "
                              "hình dạng, kích thước, màu, độ bóng và kết cấu như ảnh thật, không thêm hay bỏ loại nào")
            if show_finished:
                bottom.append(f"thành phẩm khi dùng đúng cách ({dish or use}) bày trong một bát/đĩa trắng trơn, thấy rõ phần "
                              "sản phẩm trong món — làm từ ĐÚNG phần sản phẩm ở các hình phía trên (cùng hình dạng sợi/miếng, "
                              "kích thước, màu), không thay bằng rau, nguyên liệu hay món khác trông tương tự")
            lines = [
                "Tạo MỘT ảnh duy nhất khung DỌC 9:16 (ví dụ 1080×1920 px) làm ẢNH THAM CHIẾU SẢN PHẨM cho AI tạo video. "
                "Đưa các ảnh sản phẩm thật tôi gửi kèm vào làm ảnh tham chiếu và chép mọi chi tiết từ ảnh thật; "
                "không tưởng tượng thêm, không làm đẹp, không đổi bất cứ chi tiết nào.",
                f"Sản phẩm: {name}.",
                "Nếu các ảnh có nhiều loại bao bì khác nhau (ví dụ túi và hộp), chỉ dùng MỘT loại xuất hiện rõ nhất ở ảnh "
                "đầu tiên; không trộn hai loại bao bì thành một.",
                "Bố cục từ trên xuống, nền trắng trơn kiểu studio, mọi thứ nằm trọn trong khung, không bị cắt mép:",
                "1. Vùng trên (khoảng 45% chiều cao): bao bì nhìn thẳng chính diện mặt trước, đứng thẳng, to nhất trong ảnh, "
                "thấy trọn từ đỉnh tới đáy; nhãn, logo, chữ rõ nét, đọc được, không bị lóa sáng hay che khuất.",
                "2. Vùng giữa (khoảng 25%): hai hình nhỏ hơn đặt cạnh nhau — bên trái là cùng bao bì nhìn nghiêng 3/4 "
                "(hoặc mặt sau nếu ảnh thật có mặt sau, không có thì mặt bên); bên phải là bao bì đã mở (miệng túi/nắp/hộp "
                "mở) thấy sản phẩm bên trong đúng như lúc mở thật.",
                "3. Vùng dưới (khoảng 30%): " + ("; bên cạnh là ".join(bottom) if bottom else
                                                   "phần sản phẩm bên trong đổ ra một nhúm gọn và một miếng cận cảnh") + ".",
                "Giữ đúng tỉ lệ kích thước thật giữa bao bì và từng miếng sản phẩm; cùng một ánh sáng cho mọi hình.",
                "Sao chép CHÍNH XÁC bao bì: hình dạng, chất liệu, độ trong suốt, màu, logo, chữ và vị trí chữ; không thiết kế "
                "lại, không đổi màu, không thêm chữ mới.",
            ]
            if confuse:
                lines.append(f"Phần bên trong không được giống: {'; '.join(confuse)}.")
            lines.append("Ánh sáng studio mềm đều, ảnh chân thực như chụp thật, nét căng, độ phân giải cao. Không chữ chú thích, "
                         "không mũi tên, không số thứ tự, không khung viền, không tay hay người, không đạo cụ trang trí. Không mã "
                         "QR, mã vạch (nếu bao bì có thì xoá, để trơn cùng màu bao bì).")
            return "\n".join(lines)

        bottom = []
        if show_components:
            bottom.append("the contents poured out on white: EACH component in its own small separate pile (a single kind: one "
                          "neat pile), plus one piece in a macro close-up showing its surface; exact number of kinds, shape, "
                          "size, color, gloss and texture of the real photos, nothing added or left out")
        if show_finished:
            bottom.append(f"the finished result when used the right way ({dish or use}) in a plain white bowl/plate, the "
                          "product clearly visible in it — made from EXACTLY the product shown above (same strand/piece shape, "
                          "size, color), never swapped for a similar-looking vegetable, ingredient or dish")
        lines = [
            "Create ONE single VERTICAL 9:16 image (e.g. 1080×1920 px) as a PRODUCT REFERENCE SHEET for AI video. Use the "
            "real product photos I attach as references and copy every detail from them; imagine nothing, beautify nothing, "
            "change nothing.",
            f"Product: {name}.",
            "If the photos show several packagings (e.g. a bag and a box), use only ONE — the one shown most clearly in the "
            "first photo; never merge two packagings into one.",
            "Layout from top to bottom, plain white studio background, everything fully inside the frame, nothing cropped:",
            "1. Top area (about 45% of the height): the packaging straight front-on, upright, the largest item, fully visible "
            "top to bottom; label, logo and text sharp and readable, no glare, nothing covering them.",
            "2. Middle area (about 25%): two smaller views side by side — left, the same packaging at a 3/4 angle (or its back "
            "if the photos show it, otherwise its side); right, the packaging opened (bag mouth/lid/box open) showing the "
            "product inside exactly as when really opened.",
            "3. Bottom area (about 30%): " + ("; next to it, ".join(bottom) if bottom else
                                             "the contents poured out in a neat pile plus one piece in close-up") + ".",
            "Keep the real size ratio between the packaging and each piece; the same lighting for every view.",
            "Copy the packaging EXACTLY: shape, material, transparency, colors, logo, text and text positions; no redesign, "
            "no recoloring, no new text.",
        ]
        if confuse:
            lines.append(f"The contents must not look like: {'; '.join(confuse)}.")
        lines.append("Soft even studio light, photorealistic, tack sharp, high resolution. No captions, arrows, numbers, frames, "
                     "hands, people or decorative props. No QR codes or barcodes (remove them, keep that area plain).")
        return "\n".join(lines)

    def fill_display_name(self, slug: str, name: str | None) -> None:
        """Use the name VideoScript read off the packaging when the user gave none."""
        if not name:
            return
        with self.database.connect() as db:
            db.execute("UPDATE products SET display_name = ? WHERE slug = ? AND display_name = ''",
                       (name.strip()[:200], slug))

    def add_image(self, slug: str, data: bytes, original: str, user: str | None = None) -> dict[str, Any]:
        """Store one uploaded photo; raises ValueError with the reason it was refused."""
        folder = self.folder(slug)
        if len(data) > MAX_IMAGE_BYTES:
            raise ValueError("quá 15 MB")
        try:
            # Only real images are kept (whatever the file name claims).
            with Image.open(io.BytesIO(data)) as image:
                image.verify()
                fmt = (image.format or "").upper()
        except Exception:
            raise ValueError("không phải file ảnh") from None
        ext = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp"}.get(fmt)
        if not ext:
            raise ValueError("chỉ nhận JPG, PNG, WEBP")
        stem = make_slug(Path(original).stem) or "anh"
        target = folder / f"{stem}{ext}"
        counter = 2
        while target.exists():
            target = folder / f"{stem}_{counter}{ext}"
            counter += 1
        target.write_bytes(data)
        with self.database.connect() as db:
            product_id = self._sync_one(db, folder)
            db.execute("UPDATE product_images SET created_by = ? WHERE product_id = ? AND file = ?",
                       (user, product_id, target.name))
        return {"file": target.name, "url": f"/api/products/{slug}/images/{target.name}"}

    def set_main(self, slug: str, file: str) -> dict[str, Any]:
        self.image_file(slug, file)
        self.sync(slug)
        with self.database.connect() as db:
            product_id = db.execute("SELECT id FROM products WHERE slug = ?", (slug,)).fetchone()[0]
            db.execute("UPDATE product_images SET is_main = (file = ?) WHERE product_id = ?", (file, product_id))
        return self.get(slug)

    def delete_image(self, slug: str, file: str) -> dict[str, Any]:
        self.image_file(slug, file).unlink()
        self.sync(slug)
        return self.get(slug)
