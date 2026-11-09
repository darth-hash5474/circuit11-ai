"""Accounts and each user's shelf of AI assistants (SQLite).

Security notes:
  * Passwords: scrypt (memory-hard) with a per-user random salt. The cost settings are
    stored with each hash, so they can be raised later without breaking old accounts.
    Default N=2^15, r=8, p=3 (an OWASP-recommended scrypt setting).
  * Sessions: random 256-bit tokens in an httponly cookie; only their SHA-256 is stored, so a
    leaked database can't be used to log in. Sessions expire after 30 days.
  * Every assistant read/write is scoped to its owner: another user's id looks like "not found".
  * Builds are validated against the parts catalog before they're stored.
"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
from pathlib import Path

from .catalog import LOCKED_GUARDRAILS, Build, validate

SESSION_TTL_S = 30 * 24 * 3600
MAX_ASSISTANTS = 25
MIN_PASSWORD = 10
MAX_PASSWORD = 200
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    email TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS assistants (
    id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    build_json TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS assistants_by_user ON assistants(user_id, updated_at);
"""


class AccountError(ValueError):
    """Something the user can fix; the message is safe to show."""


# --------------------------------------------------------------------------- passwords
def _scrypt_n() -> int:
    return int(os.environ.get("AGENTSHELF_SCRYPT_N") or 2 ** 15)


def hash_password(password: str) -> str:
    n, r, p = _scrypt_n(), 8, 3
    salt = os.urandom(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, maxmem=128 * 1024 * 1024, dklen=32)
    b64 = lambda b: base64.b64encode(b).decode()  # noqa: E731
    return f"scrypt${n}${r}${p}${b64(salt)}${b64(dk)}"


def check_password(password: str, stored: str) -> bool:
    try:
        _, n, r, p, salt, want = stored.split("$")
        dk = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p),
                            maxmem=128 * 1024 * 1024, dklen=32)
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(dk, base64.b64decode(want))


_DUMMY_HASH = None  # hashed once, used to keep "no such user" as slow as "wrong password"


def normalize_email(email: str) -> str:
    return (email or "").strip().lower()


def blank_build() -> dict:
    return {"name": "", "base": None, "personality": None, "skills": [], "knowledge": [],
            "guardrails": list(LOCKED_GUARDRAILS), "integrations": []}


def clean_build(build: dict) -> dict:
    """Validate a build from the browser; raise AccountError with a readable message."""
    data = {**blank_build(), **{k: build.get(k) for k in blank_build() if k in build}}
    data["guardrails"] = list(dict.fromkeys([*LOCKED_GUARDRAILS, *(data["guardrails"] or [])]))
    data["knowledge"] = [{"type": str(k.get("type", "")), "label": str(k.get("label", ""))[:60], "text": str(k.get("text", ""))[:4000]}
                         for k in (data["knowledge"] or []) if isinstance(k, dict)]
    data["name"] = str(data["name"] or "")[:40]
    problems = validate(Build(**data))
    if problems:
        raise AccountError("That setup isn't valid: " + "; ".join(problems))
    return data


class Store:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            c.executescript(SCHEMA)

    @classmethod
    def from_env(cls) -> "Store":
        root = Path(__file__).resolve().parent.parent
        return cls(Path(os.environ.get("AGENTSHELF_DATA_DIR") or root / "data") / "shelf.db")

    def _conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys = ON")
        return c

    # ----------------------------------------------------------------- users
    def create_user(self, email: str, password: str) -> int:
        email = normalize_email(email)
        if len(email) > 254 or not EMAIL_RE.match(email):
            raise AccountError("Please enter a valid email address.")
        if not (MIN_PASSWORD <= len(password or "") <= MAX_PASSWORD):
            raise AccountError(f"Passwords need at least {MIN_PASSWORD} characters.")
        if password.lower() == email or password.strip() == "" or len(set(password)) < 4:
            raise AccountError("Please choose a harder-to-guess password.")
        try:
            with self._conn() as c:
                cur = c.execute("INSERT INTO users (email, password_hash, created_at) VALUES (?, ?, ?)",
                                (email, hash_password(password), time.time()))
                return cur.lastrowid
        except sqlite3.IntegrityError:
            raise AccountError("An account with this email already exists. Try logging in.") from None

    def authenticate(self, email: str, password: str) -> int | None:
        global _DUMMY_HASH
        with self._conn() as c:
            row = c.execute("SELECT id, password_hash FROM users WHERE email = ?", (normalize_email(email),)).fetchone()
        if not row:
            _DUMMY_HASH = _DUMMY_HASH or hash_password(secrets.token_hex(8))
            check_password(password or "", _DUMMY_HASH)  # same work either way
            return None
        return row["id"] if check_password(password or "", row["password_hash"]) else None

    def get_user(self, user_id: int) -> dict | None:
        with self._conn() as c:
            row = c.execute("SELECT id, email FROM users WHERE id = ?", (user_id,)).fetchone()
        return dict(row) if row else None

    # ----------------------------------------------------------------- sessions
    def create_session(self, user_id: int) -> str:
        token = secrets.token_urlsafe(32)
        with self._conn() as c:
            c.execute("DELETE FROM sessions WHERE expires_at < ?", (time.time(),))
            c.execute("INSERT INTO sessions (token_hash, user_id, expires_at) VALUES (?, ?, ?)",
                      (hashlib.sha256(token.encode()).hexdigest(), user_id, time.time() + SESSION_TTL_S))
        return token

    def user_for(self, token: str | None) -> dict | None:
        if not token:
            return None
        with self._conn() as c:
            row = c.execute(
                "SELECT u.id, u.email FROM sessions s JOIN users u ON u.id = s.user_id "
                "WHERE s.token_hash = ? AND s.expires_at > ?",
                (hashlib.sha256(token.encode()).hexdigest(), time.time())).fetchone()
        return dict(row) if row else None

    def end_session(self, token: str | None) -> None:
        if token:
            with self._conn() as c:
                c.execute("DELETE FROM sessions WHERE token_hash = ?", (hashlib.sha256(token.encode()).hexdigest(),))

    # ----------------------------------------------------------------- the shelf
    @staticmethod
    def _row(r) -> dict:
        return {"id": r["id"], "build": json.loads(r["build_json"]), "active": bool(r["active"]),
                "created_at": r["created_at"], "updated_at": r["updated_at"]}

    def list_assistants(self, user_id: int) -> list[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM assistants WHERE user_id = ? ORDER BY updated_at DESC", (user_id,)).fetchall()
        return [self._row(r) for r in rows]

    def get_assistant(self, user_id: int, aid: str) -> dict | None:
        with self._conn() as c:
            r = c.execute("SELECT * FROM assistants WHERE id = ? AND user_id = ?", (aid, user_id)).fetchone()
        return self._row(r) if r else None

    def create_assistant(self, user_id: int, build: dict | None = None) -> dict:
        data = clean_build(build or blank_build())
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            count = c.execute("SELECT COUNT(*) FROM assistants WHERE user_id = ?", (user_id,)).fetchone()[0]
            if count >= MAX_ASSISTANTS:
                c.execute("ROLLBACK")
                raise AccountError(f"Your shelf holds up to {MAX_ASSISTANTS} assistants. Delete one to add another.")
            aid, now = secrets.token_urlsafe(9), time.time()
            c.execute("INSERT INTO assistants (id, user_id, build_json, active, created_at, updated_at) VALUES (?, ?, ?, 1, ?, ?)",
                      (aid, user_id, json.dumps(data), now, now))
            c.execute("COMMIT")
        return self.get_assistant(user_id, aid)

    def update_assistant(self, user_id: int, aid: str, build: dict | None = None, active: bool | None = None) -> dict | None:
        sets, args = ["updated_at = ?"], [time.time()]
        if build is not None:
            sets.append("build_json = ?")
            args.append(json.dumps(clean_build(build)))
        if active is not None:
            sets.append("active = ?")
            args.append(int(bool(active)))
        with self._conn() as c:
            cur = c.execute(f"UPDATE assistants SET {', '.join(sets)} WHERE id = ? AND user_id = ?", (*args, aid, user_id))
        return self.get_assistant(user_id, aid) if cur.rowcount else None

    def duplicate_assistant(self, user_id: int, aid: str) -> dict | None:
        original = self.get_assistant(user_id, aid)
        if not original:
            return None
        build = dict(original["build"])
        build["name"] = (f"{build['name']} (copy)" if build.get("name") else "")[:40]
        return self.create_assistant(user_id, build)

    def delete_assistant(self, user_id: int, aid: str) -> bool:
        with self._conn() as c:
            return c.execute("DELETE FROM assistants WHERE id = ? AND user_id = ?", (aid, user_id)).rowcount == 1
