"""Settings per dashboard user, so people do not overwrite each other's choices.

settings.json keeps the defaults plus the settings shared by everyone (SYSTEM_KEYS:
folders, services, Muse account limits); each user's own choices are stored in the
user_settings table of autovideo.db. A user without saved settings starts from
settings.json.
"""
from __future__ import annotations

import json
from typing import Any

from .config import SECRET_KEYS, SYSTEM_KEYS, load_settings, looks_like_key, normalize, save_settings
from .db import Database, dumps, now


class SettingsStore:
    def __init__(self, database: Database) -> None:
        self.database = database
        with database.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS user_settings ("
                       "username TEXT PRIMARY KEY COLLATE NOCASE, data TEXT NOT NULL, updated_at TEXT)")

    def _own(self, username: str | None) -> dict[str, Any] | None:
        if not username:
            return None
        with self.database.connect() as db:
            row = db.execute("SELECT data FROM user_settings WHERE username = ?", (username,)).fetchone()
        try:
            return json.loads(row[0]) if row else None
        except ValueError:
            return None

    def get(self, username: str | None) -> dict[str, Any]:
        shared = load_settings()
        own = self._own(username)
        if own is None:
            return shared
        # An empty own API key means "use the shared one", not "no key".
        return normalize({**shared, **{k: v for k, v in own.items()
                                       if k not in SYSTEM_KEYS and not (k in SECRET_KEYS and not v)}})

    def save(self, username: str | None, data: dict[str, Any]) -> dict[str, Any]:
        merged = normalize(data)
        for name in SECRET_KEYS:
            # The browser's password manager filled the login password into the key box (an
            # OpenCode key is a long token without spaces): never store such a value.
            if merged.get(name) and not looks_like_key(merged.get(name)):
                merged[name] = (self._own(username) or {}).get(name, "") if username else load_settings().get(name, "")
        shared = load_settings()
        # Shared keys go to settings.json (everyone sees the change), the rest to this user only.
        if any(shared.get(k) != merged[k] for k in SYSTEM_KEYS):
            save_settings({**shared, **{k: merged[k] for k in SYSTEM_KEYS}})
        if username:
            own = {k: v for k, v in merged.items() if k not in SYSTEM_KEYS}
            with self.database.connect() as db:
                db.execute("INSERT INTO user_settings VALUES (?, ?, ?) ON CONFLICT(username) DO UPDATE SET "
                           "data = excluded.data, updated_at = excluded.updated_at", (username, dumps(own), now()))
        else:
            save_settings(merged)
        return self.get(username)
