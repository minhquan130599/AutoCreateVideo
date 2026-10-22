"""Login for the dashboard: users and sessions in autovideo.db, no self-registration.

Passwords are stored as salted PBKDF2-SHA256 hashes; session cookies hold a random
token whose SHA-256 is what the database keeps.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import threading
import time

from .db import Database

DEFAULT_USERNAME = "admin"
# Seeded only when the database has no user at all; change it after the first login.
DEFAULT_PASSWORD = os.environ.get("AUTOVIDEO_ADMIN_PASSWORD", "Minhquan@130599")

SESSION_COOKIE = "acv_session"
SESSION_TTL = 7 * 24 * 3600
PBKDF2_ROUNDS = 310_000
MIN_PASSWORD_LENGTH = 8

# Brute-force guard: too many failures from one IP locks that IP out for a while.
MAX_FAILURES = 10
FAILURE_WINDOW = 15 * 60


def _hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ROUNDS)
    return f"pbkdf2_sha256${PBKDF2_ROUNDS}${salt.hex()}${digest.hex()}"


def _verify_password(password: str, stored: str) -> bool:
    try:
        _, rounds, salt_hex, digest_hex = stored.split("$")
        digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(rounds))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(digest.hex(), digest_hex)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class AuthStore:
    def __init__(self, database: Database) -> None:
        self.database = database
        self._failures: dict[str, list[float]] = {}
        self._lock = threading.Lock()
        with self._db() as db:
            if db.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
                db.execute("INSERT INTO users (username, password_hash, created_at) VALUES (?, ?, ?)",
                           (DEFAULT_USERNAME, _hash_password(DEFAULT_PASSWORD), int(time.time())))

    def _db(self):
        return self.database.connect()

    # ---- brute-force guard
    def is_locked(self, ip: str) -> bool:
        now = time.time()
        with self._lock:
            recent = [t for t in self._failures.get(ip, []) if now - t < FAILURE_WINDOW]
            self._failures[ip] = recent
            return len(recent) >= MAX_FAILURES

    def _record_failure(self, ip: str) -> None:
        with self._lock:
            self._failures.setdefault(ip, []).append(time.time())

    # ---- login / sessions
    def login(self, username: str, password: str, ip: str, user_agent: str) -> str | None:
        """Returns a new session token, or None for bad credentials."""
        with self._db() as db:
            row = db.execute("SELECT id, password_hash FROM users WHERE username = ?", (username.strip(),)).fetchone()
            # Hash even for unknown users so response time does not reveal valid names.
            ok = _verify_password(password, row[1] if row else _hash_password("x"))
            if not row or not ok:
                self._record_failure(ip)
                return None
            token = secrets.token_urlsafe(32)
            now = int(time.time())
            db.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))
            db.execute("INSERT INTO sessions VALUES (?, ?, ?, ?, ?, ?)",
                       (_token_hash(token), row[0], now, now + SESSION_TTL, ip, user_agent[:200]))
        with self._lock:
            self._failures.pop(ip, None)
        return token

    def user_for(self, token: str | None) -> dict | None:
        if not token:
            return None
        with self._db() as db:
            row = db.execute(
                "SELECT users.id, users.username FROM sessions JOIN users ON users.id = sessions.user_id "
                "WHERE sessions.token_hash = ? AND sessions.expires_at > ?",
                (_token_hash(token), int(time.time()))).fetchone()
        return {"id": row[0], "username": row[1]} if row else None

    def logout(self, token: str | None) -> None:
        if token:
            with self._db() as db:
                db.execute("DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),))

    def change_password(self, user_id: int, current: str, new: str, keep_token: str | None) -> None:
        if len(new) < MIN_PASSWORD_LENGTH:
            raise ValueError(f"Mật khẩu mới cần ít nhất {MIN_PASSWORD_LENGTH} ký tự")
        with self._db() as db:
            row = db.execute("SELECT password_hash FROM users WHERE id = ?", (user_id,)).fetchone()
            if not row or not _verify_password(current, row[0]):
                raise PermissionError("Mật khẩu hiện tại không đúng")
            db.execute("UPDATE users SET password_hash = ?, password_changed_at = ? WHERE id = ?",
                       (_hash_password(new), int(time.time()), user_id))
            # Sign out every other session of this user.
            db.execute("DELETE FROM sessions WHERE user_id = ? AND token_hash != ?",
                       (user_id, _token_hash(keep_token or "")))
