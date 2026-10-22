"""Reset a dashboard password from the command line (forgotten password).

    ..\\MuseAI-API\\.venv\\Scripts\\python.exe -m autovideo.reset_password admin "NewPassword123"

Creates the user when it does not exist; signs out all of that user's sessions.
"""
from __future__ import annotations

import sys
import time

from .auth import MIN_PASSWORD_LENGTH, _hash_password
from .db import Database


def main() -> None:
    if len(sys.argv) != 3:
        print(__doc__)
        sys.exit(2)
    username, password = sys.argv[1].strip(), sys.argv[2]
    if len(password) < MIN_PASSWORD_LENGTH:
        sys.exit(f"Mật khẩu cần ít nhất {MIN_PASSWORD_LENGTH} ký tự")
    with Database().connect() as db:
        row = db.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone()
        if row is None:
            db.execute("INSERT INTO users (username, password_hash, created_at) VALUES (?, ?, ?)",
                       (username, _hash_password(password), int(time.time())))
            print(f"Đã tạo tài khoản {username}")
        else:
            db.execute("UPDATE users SET password_hash = ?, password_changed_at = ? WHERE id = ?",
                       (_hash_password(password), int(time.time()), row[0]))
            db.execute("DELETE FROM sessions WHERE user_id = ?", (row[0],))
            print(f"Đã đặt lại mật khẩu cho {username}")


if __name__ == "__main__":
    main()
