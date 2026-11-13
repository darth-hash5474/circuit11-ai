"""SQLite storage: the businesses you set up, what visitors said, and the messages left for the owner."""
from __future__ import annotations

import secrets
import sqlite3
import time
from contextlib import contextmanager
from datetime import date
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS businesses (
    id INTEGER PRIMARY KEY AUTOINCREMENT, site_key TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL, owner_email TEXT NOT NULL, facts TEXT NOT NULL DEFAULT '', greeting TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT, business_id INTEGER NOT NULL REFERENCES businesses(id) ON DELETE CASCADE,
    conv TEXT NOT NULL, role TEXT NOT NULL, text TEXT NOT NULL, at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS messages_conv ON messages(business_id, conv, id);
CREATE TABLE IF NOT EXISTS handoffs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, business_id INTEGER NOT NULL REFERENCES businesses(id) ON DELETE CASCADE,
    conv TEXT, name TEXT, contact TEXT NOT NULL, message TEXT NOT NULL, emailed INTEGER NOT NULL DEFAULT 0, at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS usage (day TEXT NOT NULL, kind TEXT NOT NULL, n INTEGER NOT NULL, PRIMARY KEY(day, kind));
CREATE TABLE IF NOT EXISTS sso_used (jti TEXT PRIMARY KEY, exp REAL NOT NULL);
"""

EDITABLE = {"name", "owner_email", "facts", "greeting", "active"}


class Db:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        with self._c() as c:
            c.executescript(SCHEMA)

    @contextmanager
    def _c(self):
        c = sqlite3.connect(self.path, timeout=15)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys = ON")
        try:
            with c:
                yield c
        finally:
            c.close()

    # ------------------------------------------------------------- businesses
    def add_business(self, name: str, owner_email: str, facts: str = "", greeting: str = "") -> int:
        with self._c() as c:
            return c.execute(
                "INSERT INTO businesses (site_key, name, owner_email, facts, greeting, created_at) VALUES (?,?,?,?,?,?)",
                ("rk_" + secrets.token_urlsafe(18), name, owner_email, facts, greeting, time.time())).lastrowid

    def business(self, bid: int) -> dict | None:
        with self._c() as c:
            row = c.execute("SELECT * FROM businesses WHERE id = ?", (bid,)).fetchone()
        return dict(row) if row else None

    def by_key(self, key: str) -> dict | None:
        with self._c() as c:
            row = c.execute("SELECT * FROM businesses WHERE site_key = ? AND active = 1", (key or "",)).fetchone()
        return dict(row) if row else None

    def businesses(self) -> list[dict]:
        with self._c() as c:
            return [dict(r) for r in c.execute("SELECT * FROM businesses ORDER BY id DESC")]

    def update_business(self, bid: int, **fields) -> None:
        bad = set(fields) - EDITABLE
        if bad:
            raise ValueError(f"can't set {sorted(bad)}")
        if fields:
            with self._c() as c:
                c.execute(f"UPDATE businesses SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?", (*fields.values(), bid))

    def delete_business(self, bid: int) -> None:
        with self._c() as c:
            c.execute("DELETE FROM businesses WHERE id = ?", (bid,))

    def new_key(self, bid: int) -> None:
        with self._c() as c:
            c.execute("UPDATE businesses SET site_key = ? WHERE id = ?", ("rk_" + secrets.token_urlsafe(18), bid))

    # ------------------------------------------------------------- conversations
    def add_message(self, bid: int, conv: str, role: str, text: str) -> None:
        with self._c() as c:
            c.execute("INSERT INTO messages (business_id, conv, role, text, at) VALUES (?,?,?,?,?)", (bid, conv, role, text, time.time()))

    def history(self, bid: int, conv: str, limit: int = 12) -> list[dict]:
        with self._c() as c:
            rows = c.execute("SELECT role, text FROM messages WHERE business_id = ? AND conv = ? ORDER BY id DESC LIMIT ?",
                             (bid, conv, limit)).fetchall()
        return [dict(r) for r in reversed(rows)]

    def recent_conversations(self, bid: int, limit: int = 15) -> list[dict]:
        with self._c() as c:
            convs = c.execute("SELECT conv, MAX(id) AS last FROM messages WHERE business_id = ? GROUP BY conv ORDER BY last DESC LIMIT ?",
                              (bid, limit)).fetchall()
            return [{"conv": r["conv"], "messages": [dict(m) for m in c.execute(
                "SELECT role, text, at FROM messages WHERE business_id = ? AND conv = ? ORDER BY id", (bid, r["conv"]))]} for r in convs]

    def delete_old_messages(self, max_age_days: int) -> None:
        if max_age_days > 0:
            with self._c() as c:
                c.execute("DELETE FROM messages WHERE at < ?", (time.time() - max_age_days * 86400,))

    # ------------------------------------------------------------- handoffs
    def add_handoff(self, bid: int, conv: str, name: str, contact: str, message: str) -> int:
        with self._c() as c:
            return c.execute("INSERT INTO handoffs (business_id, conv, name, contact, message, at) VALUES (?,?,?,?,?,?)",
                             (bid, conv, name, contact, message, time.time())).lastrowid

    def mark_emailed(self, hid: int) -> None:
        with self._c() as c:
            c.execute("UPDATE handoffs SET emailed = 1 WHERE id = ?", (hid,))

    def handoffs(self, bid: int, limit: int = 30) -> list[dict]:
        with self._c() as c:
            return [dict(r) for r in c.execute("SELECT * FROM handoffs WHERE business_id = ? ORDER BY id DESC LIMIT ?", (bid, limit))]

    # ------------------------------------------------------------- limits and sign-in
    def bump_usage(self, kind: str) -> int:
        day = date.today().isoformat()
        with self._c() as c:
            c.execute("INSERT INTO usage (day, kind, n) VALUES (?,?,1) ON CONFLICT(day, kind) DO UPDATE SET n = n + 1", (day, kind))
            return c.execute("SELECT n FROM usage WHERE day = ? AND kind = ?", (day, kind)).fetchone()["n"]

    def usage_today(self, kind: str) -> int:
        with self._c() as c:
            row = c.execute("SELECT n FROM usage WHERE day = ? AND kind = ?", (date.today().isoformat(), kind)).fetchone()
        return row["n"] if row else 0

    def use_sso_token(self, jti: str, exp: float, now: float) -> bool:
        with self._c() as c:
            c.execute("DELETE FROM sso_used WHERE exp < ?", (now,))
            return c.execute("INSERT OR IGNORE INTO sso_used (jti, exp) VALUES (?,?)", (jti, exp)).rowcount == 1
