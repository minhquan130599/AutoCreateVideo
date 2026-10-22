"""Products: name, notes and photo list in autovideo.db; the photo files themselves
stay in products/<slug>/.

Folders and photos copied in by hand are picked up automatically (sync), and
photos deleted by hand disappear from the list.
"""
from __future__ import annotations

import io
import re
from pathlib import Path
from typing import Any

from PIL import Image

from .config import load_settings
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
            "created_at": row["created_at"],
            "created_by": row["created_by"],
            "image_count": len(images),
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

    def update(self, slug: str, display_name: str | None = None, notes: str | None = None) -> dict[str, Any]:
        self.folder(slug)
        self.sync(slug)
        changes = {}
        if display_name is not None:
            changes["display_name"] = display_name.strip()[:200]
        if notes is not None:
            changes["notes"] = notes.strip()[:MAX_TEXT]
        if changes:
            with self.database.connect() as db:
                db.execute(f"UPDATE products SET {', '.join(f'{k} = ?' for k in changes)}, updated_at = ? "
                           "WHERE slug = ?", [*changes.values(), now(), slug])
        return self.get(slug)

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
