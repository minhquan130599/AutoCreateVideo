"""One SQLite database (autovideo.db) for everything the dashboard keeps:
users / sessions, products and their photos, tasks (run history), the video library
and error reports.

Photos and videos stay as files on disk (products/, output/); the database only
holds their names and paths. On first start, the older file-based data
(auth.db, library.json, runs/*.json) is imported once and left untouched as a backup.
"""
from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

from .config import APP_ROOT, RUNS_DIR

DB_PATH = APP_ROOT / "autovideo.db"
LEGACY_AUTH_DB = APP_ROOT / "auth.db"
LEGACY_LIBRARY = APP_ROOT / "library.json"

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_hash TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    password_changed_at INTEGER
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    ip TEXT,
    user_agent TEXT
);
CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slug TEXT NOT NULL UNIQUE,              -- folder name inside products/
    display_name TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    created_by TEXT,
    updated_at TEXT
);
CREATE TABLE IF NOT EXISTS product_images (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
    file TEXT NOT NULL,                     -- file name inside products/<slug>/
    is_main INTEGER NOT NULL DEFAULT 0,
    size INTEGER,
    created_at TEXT NOT NULL,
    created_by TEXT,
    UNIQUE (product_id, file)
);
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,                    -- also the folder name inside output/
    created_at TEXT NOT NULL,
    created_by TEXT,
    status TEXT NOT NULL,                   -- running | finished | stopped
    finished_at TEXT,
    products TEXT NOT NULL DEFAULT '',      -- product slugs, comma separated
    summary TEXT NOT NULL DEFAULT '{}',     -- counts for the history list
    settings TEXT NOT NULL DEFAULT '{}',    -- settings snapshot (without the API key)
    data TEXT NOT NULL                      -- the full task: products, scripts, variants, logs
);
CREATE INDEX IF NOT EXISTS tasks_created ON tasks (created_at);
CREATE TABLE IF NOT EXISTS videos (
    id TEXT PRIMARY KEY,
    key TEXT UNIQUE,                        -- "<task id>:<variant id>"
    run_id TEXT,
    date TEXT,
    created_at TEXT,
    product TEXT,
    product_name TEXT,
    variant_index INTEGER,
    title TEXT,
    concept TEXT,
    caption TEXT,
    hashtags TEXT,                          -- JSON list
    video_url TEXT,
    account TEXT,
    session_id TEXT,
    versions TEXT,                          -- JSON
    mode TEXT,                              -- JSON
    image_source TEXT,
    script_path TEXT,
    run_created_at TEXT,
    created_by TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    status_changed_at TEXT,
    downloads INTEGER NOT NULL DEFAULT 0,
    last_download_at TEXT,
    error_reason TEXT,
    error_at TEXT,
    error_by TEXT,
    removed INTEGER NOT NULL DEFAULT 0      -- removed from the dashboard (file kept)
);
CREATE INDEX IF NOT EXISTS videos_date ON videos (date);
CREATE TABLE IF NOT EXISTS error_reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    video_id TEXT NOT NULL,
    reported_at TEXT NOT NULL,
    reported_by TEXT,
    reason TEXT NOT NULL,
    details TEXT                            -- JSON: everything written to the log file
);
CREATE INDEX IF NOT EXISTS error_reports_video ON error_reports (video_id);
"""

VIDEO_JSON_FIELDS = ("hashtags", "versions", "mode")


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


class Database:
    def __init__(self, path: Path | None = None, legacy_root: Path | None = None) -> None:
        path = path or DB_PATH
        legacy_root = legacy_root or path.parent
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode = WAL")  # readers do not block the writer
            db.executescript(SCHEMA)
        if legacy_root is not None:
            self._import_legacy(legacy_root)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        try:
            with db:  # commit on success, roll back on error
                yield db
        finally:
            db.close()

    def meta(self, key: str) -> str | None:
        with self.connect() as db:
            row = db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self.connect() as db:
            db.execute("INSERT INTO meta VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                       (key, value))

    # ---- one-time import of the older file-based data
    def _import_legacy(self, root: Path) -> None:
        if self.meta("legacy_imported"):
            return
        counts = {"users": 0, "sessions": 0, "videos": 0, "tasks": 0}
        with self.connect() as db:
            auth_db = root / LEGACY_AUTH_DB.name
            if auth_db.is_file() and not db.execute("SELECT COUNT(*) FROM users").fetchone()[0]:
                db.execute("ATTACH DATABASE ? AS old", (str(auth_db),))
                try:
                    counts["users"] = db.execute(
                        "INSERT INTO users SELECT id, username, password_hash, created_at, password_changed_at "
                        "FROM old.users").rowcount
                    counts["sessions"] = db.execute(
                        "INSERT INTO sessions SELECT * FROM old.sessions").rowcount
                except sqlite3.DatabaseError:
                    pass
            library = root / LEGACY_LIBRARY.name
            if library.is_file():
                try:
                    data = json.loads(library.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    data = {}
                for item in data.get("items", []):
                    if item.get("id"):
                        counts["videos"] += insert_video(db, item)
                for key in data.get("removed_keys", []):
                    # Remembered so the video never comes back from old tasks.
                    db.execute("INSERT OR IGNORE INTO videos (id, key, status, removed) VALUES (?, ?, 'skipped', 1)",
                               (uuid.uuid4().hex[:12], key))
            runs_dir = root / RUNS_DIR.name
            for run_file in sorted(runs_dir.glob("*.json")) if runs_dir.is_dir() else []:
                try:
                    run = json.loads(run_file.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if run.get("id"):
                    run.setdefault("created_by", None)
                    counts["tasks"] += write_task(db, run, insert_only=True)
            db.execute("INSERT OR REPLACE INTO meta VALUES ('legacy_imported', ?)",
                       (dumps({"at": now(), **counts}),))


def insert_video(db: sqlite3.Connection, item: dict[str, Any]) -> int:
    columns = [row[1] for row in db.execute("PRAGMA table_info(videos)")]
    values = {k: item.get(k) for k in columns if k in item}
    for field in VIDEO_JSON_FIELDS:
        if field in values and values[field] is not None:
            values[field] = dumps(values[field])
    values.setdefault("status", "pending")
    names = ", ".join(values)
    marks = ", ".join("?" for _ in values)
    return db.execute(f"INSERT OR IGNORE INTO videos ({names}) VALUES ({marks})", list(values.values())).rowcount


def video_row(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    for field in VIDEO_JSON_FIELDS:
        try:
            item[field] = json.loads(item[field]) if item.get(field) else ([] if field == "hashtags" else None)
        except ValueError:
            item[field] = [] if field == "hashtags" else None
    item.pop("removed", None)
    return item


# ---- tasks
def task_summary(run: dict[str, Any]) -> dict[str, Any]:
    variants = [v for p in run.get("products", []) for v in p.get("variants", [])]
    count = lambda *stages: sum(v.get("stage") in stages for v in variants)  # noqa: E731
    return {
        "products": len(run.get("products", [])),
        "product_names": [p.get("product_name") or p["name"] for p in run.get("products", [])][:12],
        "variants": len(variants),
        "done": count("done"),
        "running": count("images", "video", "voice"),
        "queued": count("queued"),
        "failed": count("failed", "stopped")
                  + sum(1 for p in run.get("products", []) if p.get("stage") == "failed" and not p.get("variants")),
        "waiting": count("need_storyboard"),
        "scripting": sum(1 for p in run.get("products", []) if p.get("stage") in ("script_queued", "script")),
    }


def write_task(db: sqlite3.Connection, run: dict[str, Any], insert_only: bool = False) -> int:
    values = (
        run["id"], run.get("created_at") or now(), run.get("created_by"), run.get("status") or "finished",
        run.get("finished_at"), ",".join(p["name"] for p in run.get("products", [])),
        dumps(task_summary(run)), dumps(run.get("settings") or {}), dumps(run),
    )
    if insert_only:
        return db.execute("INSERT OR IGNORE INTO tasks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", values).rowcount
    return db.execute(
        "INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET "
        "status = excluded.status, finished_at = excluded.finished_at, products = excluded.products, "
        "summary = excluded.summary, settings = excluded.settings, data = excluded.data", values).rowcount
