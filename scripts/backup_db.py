from __future__ import annotations

import argparse
from datetime import datetime, timezone
import os
import sqlite3

from backend.app.core.config import settings


def backup_sqlite_db(source_path: str, dest_path: str) -> str:
    """Backup SQLite database an toàn khi đang bật WAL mode bằng SQLite Online Backup API."""
    if not os.path.exists(source_path):
        raise FileNotFoundError(f"Database không tồn tại: {source_path}")
    os.makedirs(os.path.dirname(os.path.abspath(dest_path)), exist_ok=True)
    src = sqlite3.connect(source_path, timeout=30.0)
    dst = sqlite3.connect(dest_path)
    try:
        src.backup(dst)
        dst.commit()
    finally:
        dst.close()
        src.close()
    return dest_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Backup EduMark SQLite database safely (WAL-aware)")
    parser.add_argument("--source", default=settings.DB_PATH)
    parser.add_argument("--dest", default="")
    args = parser.parse_args()

    dest = args.dest
    if not dest:
        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        dest = os.path.join(os.path.dirname(os.path.abspath(args.source)), "backups", f"edumark_{ts}.db")
    out = backup_sqlite_db(args.source, dest)
    print(f"Backup OK: {out}")


if __name__ == "__main__":
    main()
