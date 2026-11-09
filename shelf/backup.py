"""Daily copies of the account database, kept next to it on the same disk.

Two layers of protection (see README "Backups"):
  1. Fly volume snapshots (fly.toml `snapshot_retention`): protect against losing the whole disk.
  2. These daily copies: quick to restore after a bad update or an accidental change.
The copy uses SQLite's online backup, so it's consistent even while the app is writing.
"""
import os
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

KEEP_COPIES = 7
EVERY_S = 24 * 3600


def backup_now(db_path: Path, backup_dir: Path, keep: int = KEEP_COPIES, now: float | None = None) -> Path:
    """Write backups/shelf-YYYY-MM-DD.db (replacing today's copy) and delete all but the newest `keep`."""
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.fromtimestamp(now or time.time(), timezone.utc).strftime("%Y-%m-%d")
    target = backup_dir / f"shelf-{stamp}.db"
    partial = target.with_suffix(".partial")
    src = sqlite3.connect(db_path)
    dst = sqlite3.connect(partial)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    os.replace(partial, target)             # never leave a half-written copy behind
    for old in sorted(backup_dir.glob("shelf-*.db"))[:-keep]:
        old.unlink()
    return target


def start_daily_backups(db_path: Path, backup_dir: Path, log=print) -> threading.Thread:
    """Back up a minute after startup, then once a day, in a background thread."""
    def loop():
        time.sleep(60)
        while True:
            try:
                log(f"backup written: {backup_now(db_path, backup_dir)}")
            except Exception as exc:  # a failed backup must never take the site down
                log(f"backup failed: {exc!r}")
            time.sleep(EVERY_S)
    thread = threading.Thread(target=loop, name="daily-backup", daemon=True)
    thread.start()
    return thread
