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

from .catalog import LOCKED_GUARDRAILS, Build, quote, validate

SESSION_TTL_S = 30 * 24 * 3600
MAX_ASSISTANTS = 25
MIN_PASSWORD = 10
MAX_PASSWORD = 200
RESET_TTL_S = 30 * 60      # a password reset link works for 30 minutes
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
    active INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS assistants_by_user ON assistants(user_id, updated_at);
CREATE TABLE IF NOT EXISTS assistant_billing (
    assistant_id TEXT PRIMARY KEY REFERENCES assistants(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    stripe_customer_id TEXT,
    stripe_subscription_id TEXT UNIQUE,
    checkout_session_id TEXT,
    checkout_url TEXT,
    checkout_expires_at REAL,
    amount_cents INTEGER,
    status TEXT NOT NULL DEFAULT 'inactive',
    event_created INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS password_resets (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS go_live_codes (
    assistant_id TEXT PRIMARY KEY REFERENCES assistants(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    code_hash TEXT NOT NULL,
    expires_at REAL NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    verified_at REAL,
    created_at REAL NOT NULL
);
"""


# Columns added after the first release. CREATE TABLE IF NOT EXISTS never changes a table that
# already exists, so older databases get these added on startup. Add new columns here too.
ADDED_COLUMNS = {
    "assistant_billing": {"amount_cents": "INTEGER"},
}


def upgrade_old_tables(c) -> None:
    for table, columns in ADDED_COLUMNS.items():
        have = {r[1] for r in c.execute(f"PRAGMA table_info({table})")}
        for name, kind in columns.items():
            if name not in have:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")


class AccountError(ValueError):
    """Something the user can fix; the message is safe to show."""


# --------------------------------------------------------------------------- passwords
def _scrypt_n() -> int:
    return int(os.environ.get("CORTEXMODS_SCRYPT_N") or 2 ** 15)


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
            upgrade_old_tables(c)
            c.execute("UPDATE assistants SET active = 0 WHERE NOT EXISTS "
                      "(SELECT 1 FROM assistant_billing b WHERE b.assistant_id = assistants.id AND b.status = 'active')")

    @classmethod
    def from_env(cls) -> "Store":
        root = Path(__file__).resolve().parent.parent
        return cls(Path(os.environ.get("CORTEXMODS_DATA_DIR") or root / "data") / "shelf.db")

    def _conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys = ON")
        return c

    # ----------------------------------------------------------------- users
    @staticmethod
    def _check_new_password(email: str, password: str) -> None:
        if not (MIN_PASSWORD <= len(password or "") <= MAX_PASSWORD):
            raise AccountError(f"Passwords need at least {MIN_PASSWORD} characters.")
        if password.lower() == email or password.strip() == "" or len(set(password)) < 4:
            raise AccountError("Please choose a harder-to-guess password.")

    def create_user(self, email: str, password: str) -> int:
        email = normalize_email(email)
        if len(email) > 254 or not EMAIL_RE.match(email):
            raise AccountError("Please enter a valid email address.")
        self._check_new_password(email, password)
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

    # ----------------------------------------------------------------- deleting an account
    def open_billing(self, user_id: int) -> dict:
        """Stripe things to stop before an account is deleted: live subscriptions and open checkouts."""
        with self._conn() as c:
            rows = c.execute("SELECT stripe_subscription_id, checkout_session_id, status FROM assistant_billing "
                             "WHERE user_id = ?", (user_id,)).fetchall()
        return {
            "subscriptions": [r["stripe_subscription_id"] for r in rows if r["stripe_subscription_id"]
                              and r["status"] not in ("canceled", "incomplete_expired")],
            "checkouts": [r["checkout_session_id"] for r in rows if r["checkout_session_id"]
                          and r["status"] == "checkout_pending"],
        }

    def delete_user(self, user_id: int) -> bool:
        """Delete the account and everything under it (assistants, publications, sessions, codes)."""
        with self._conn() as c:
            return c.execute("DELETE FROM users WHERE id = ?", (user_id,)).rowcount == 1

    # ----------------------------------------------------------------- password reset
    def create_password_reset(self, email: str) -> tuple[str, str] | None:
        """(email, one-time token) if the account exists. Only the token's hash is stored."""
        with self._conn() as c:
            row = c.execute("SELECT id, email FROM users WHERE email = ?", (normalize_email(email),)).fetchone()
            if not row:
                return None
            token = secrets.token_urlsafe(32)
            c.execute("DELETE FROM password_resets WHERE user_id = ? OR expires_at < ?", (row["id"], time.time()))
            c.execute("INSERT INTO password_resets (token_hash, user_id, expires_at) VALUES (?, ?, ?)",
                      (hashlib.sha256(token.encode()).hexdigest(), row["id"], time.time() + RESET_TTL_S))
        return row["email"], token

    def reset_password(self, token: str, password: str) -> int:
        """Use a reset link: set the new password, end every old login, and use up the link."""
        with self._conn() as c:
            row = c.execute("SELECT r.user_id, u.email FROM password_resets r JOIN users u ON u.id = r.user_id "
                            "WHERE r.token_hash = ? AND r.expires_at > ?",
                            (hashlib.sha256((token or "").encode()).hexdigest(), time.time())).fetchone()
        if not row:
            raise AccountError("This reset link has expired or was already used. Please request a new one.")
        self._check_new_password(row["email"], password)
        with self._conn() as c:
            c.execute("UPDATE users SET password_hash = ? WHERE id = ?", (hash_password(password), row["user_id"]))
            c.execute("DELETE FROM sessions WHERE user_id = ?", (row["user_id"],))
            c.execute("DELETE FROM password_resets WHERE user_id = ?", (row["user_id"],))
        return row["user_id"]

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
                "billing_status": r["billing_status"], "billing_amount_cents": r["billing_amount_cents"],
                "created_at": r["created_at"],
                "updated_at": r["updated_at"]}

    def list_assistants(self, user_id: int) -> list[dict]:
        with self._conn() as c:
            rows = c.execute(
                "SELECT a.*, COALESCE(b.status, 'inactive') AS billing_status, "
                "b.amount_cents AS billing_amount_cents FROM assistants a "
                "LEFT JOIN assistant_billing b ON b.assistant_id = a.id "
                "WHERE a.user_id = ? ORDER BY a.updated_at DESC", (user_id,)).fetchall()
        return [self._row(r) for r in rows]

    def get_assistant(self, user_id: int, aid: str) -> dict | None:
        with self._conn() as c:
            r = c.execute(
                "SELECT a.*, COALESCE(b.status, 'inactive') AS billing_status, "
                "b.amount_cents AS billing_amount_cents FROM assistants a "
                "LEFT JOIN assistant_billing b ON b.assistant_id = a.id "
                "WHERE a.id = ? AND a.user_id = ?", (aid, user_id)).fetchone()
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
            c.execute("INSERT INTO assistants (id, user_id, build_json, active, created_at, updated_at) VALUES (?, ?, ?, 0, ?, ?)",
                      (aid, user_id, json.dumps(data), now, now))
            c.execute("COMMIT")
        return self.get_assistant(user_id, aid)

    def update_assistant(self, user_id: int, aid: str, build: dict | None = None, active: bool | None = None) -> dict | None:
        with self._conn() as c:
            row = c.execute(
                "SELECT a.build_json, b.status, b.amount_cents FROM assistants a "
                "LEFT JOIN assistant_billing b ON b.assistant_id = a.id "
                "WHERE a.id = ? AND a.user_id = ?", (aid, user_id)).fetchone()
        if not row:
            return None
        sets, args = ["updated_at = ?"], [time.time()]
        if build is not None:
            data = clean_build(build)
            billed = row["amount_cents"]
            if row["status"] in ("active", "checkout_pending") and billed is not None:
                amount = int(quote(Build(**data))["total_usd"] * 100)
                if amount != billed:
                    raise AccountError("This assistant's monthly price is locked while checkout or a subscription is active.")
            sets.append("build_json = ?")
            args.append(json.dumps(data))
        if active is not None and bool(active) != bool(row["status"] == "active"):
            raise AccountError("Live status follows the Stripe subscription. Manage billing from your shelf.")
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
            row = c.execute(
                "SELECT b.status, b.checkout_expires_at, b.stripe_subscription_id FROM assistants a "
                "LEFT JOIN assistant_billing b ON b.assistant_id = a.id "
                "WHERE a.id = ? AND a.user_id = ?", (aid, user_id)).fetchone()
            if not row:
                return False
            if row["stripe_subscription_id"] and row["status"] not in ("canceled", "incomplete_expired"):
                raise AccountError("Cancel this assistant's subscription in Manage billing before deleting it.")
            if row["status"] == "checkout_pending" and row["checkout_expires_at"] \
                    and row["checkout_expires_at"] > time.time():
                raise AccountError("Finish or wait for checkout to expire before deleting this assistant.")
            return c.execute("DELETE FROM assistants WHERE id = ? AND user_id = ?", (aid, user_id)).rowcount == 1

    def issue_go_live_code(self, user_id: int, aid: str, code: str, ttl_s: int = 600) -> bool:
        now = time.time()
        with self._conn() as c:
            owned = c.execute("SELECT 1 FROM assistants WHERE id = ? AND user_id = ?", (aid, user_id)).fetchone()
            if not owned:
                return False
            c.execute(
                "INSERT INTO go_live_codes (assistant_id, user_id, code_hash, expires_at, attempts, verified_at, created_at) "
                "VALUES (?, ?, ?, ?, 0, NULL, ?) ON CONFLICT(assistant_id) DO UPDATE SET "
                "user_id = excluded.user_id, code_hash = excluded.code_hash, expires_at = excluded.expires_at, "
                "attempts = 0, verified_at = NULL, created_at = excluded.created_at",
                (aid, user_id, hashlib.sha256(code.encode()).hexdigest(), now + ttl_s, now))
        return True

    def verify_go_live_code(self, user_id: int, aid: str, code: str, max_attempts: int = 5) -> bool:
        now = time.time()
        candidate = hashlib.sha256(code.encode()).hexdigest()
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute(
                "SELECT code_hash, expires_at, attempts, verified_at FROM go_live_codes "
                "WHERE assistant_id = ? AND user_id = ?", (aid, user_id)).fetchone()
            if not row or row["expires_at"] <= now or row["attempts"] >= max_attempts:
                c.execute("DELETE FROM go_live_codes WHERE assistant_id = ? AND user_id = ?", (aid, user_id))
                c.execute("COMMIT")
                return False
            if not hmac.compare_digest(candidate, row["code_hash"]):
                attempts = row["attempts"] + 1
                if attempts >= max_attempts:
                    c.execute("DELETE FROM go_live_codes WHERE assistant_id = ? AND user_id = ?", (aid, user_id))
                else:
                    c.execute("UPDATE go_live_codes SET attempts = ? WHERE assistant_id = ? AND user_id = ?",
                              (attempts, aid, user_id))
                c.execute("COMMIT")
                return False
            if row["verified_at"] is None:
                c.execute("UPDATE go_live_codes SET verified_at = ? WHERE assistant_id = ? AND user_id = ?",
                          (now, aid, user_id))
            c.execute("COMMIT")
        return True

    def billing_for(self, user_id: int, aid: str) -> dict | None:
        with self._conn() as c:
            row = c.execute(
                "SELECT b.* FROM assistant_billing b JOIN assistants a ON a.id = b.assistant_id "
                "WHERE a.id = ? AND a.user_id = ? AND b.user_id = ?", (aid, user_id, user_id)).fetchone()
        return dict(row) if row else None

    def save_checkout(self, user_id: int, aid: str, session_id: str, url: str,
                      expires_at: float, amount_cents: int) -> None:
        now = time.time()
        with self._conn() as c:
            c.execute(
                "INSERT INTO assistant_billing (assistant_id, user_id, checkout_session_id, checkout_url, "
                "checkout_expires_at, amount_cents, status, updated_at) SELECT id, user_id, ?, ?, ?, ?, 'checkout_pending', ? "
                "FROM assistants WHERE id = ? AND user_id = ? "
                "ON CONFLICT(assistant_id) DO UPDATE SET checkout_session_id = excluded.checkout_session_id, "
                "checkout_url = excluded.checkout_url, checkout_expires_at = excluded.checkout_expires_at, "
                "amount_cents = excluded.amount_cents, "
                "status = CASE WHEN assistant_billing.status = 'active' THEN 'active' ELSE 'checkout_pending' END, "
                "updated_at = excluded.updated_at",
                (session_id, url, expires_at, amount_cents, now, aid, user_id))

    def apply_subscription_event(self, aid: str, user_id: int, customer_id: str | None,
                                subscription_id: str, status: str, event_created: int) -> bool:
        now = time.time()
        active = status == "active"
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            owned = c.execute("SELECT 1 FROM assistants WHERE id = ? AND user_id = ?", (aid, user_id)).fetchone()
            if not owned:
                c.execute("ROLLBACK")
                return False
            old = c.execute("SELECT event_created FROM assistant_billing WHERE assistant_id = ?", (aid,)).fetchone()
            if old and event_created < old["event_created"]:
                c.execute("COMMIT")
                return True
            c.execute(
                "INSERT INTO assistant_billing (assistant_id, user_id, stripe_customer_id, stripe_subscription_id, "
                "status, event_created, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(assistant_id) DO UPDATE SET stripe_customer_id = COALESCE(excluded.stripe_customer_id, "
                "assistant_billing.stripe_customer_id), stripe_subscription_id = excluded.stripe_subscription_id, "
                "checkout_session_id = NULL, checkout_url = NULL, checkout_expires_at = NULL, status = excluded.status, "
                "event_created = excluded.event_created, updated_at = excluded.updated_at",
                (aid, user_id, customer_id, subscription_id, status, event_created, now))
            c.execute("UPDATE assistants SET active = ?, updated_at = ? WHERE id = ? AND user_id = ?",
                      (int(active), now, aid, user_id))
            c.execute("DELETE FROM go_live_codes WHERE assistant_id = ? AND user_id = ?", (aid, user_id))
            c.execute("COMMIT")
        return True

    def update_subscription_status(self, subscription_id: str, status: str, event_created: int) -> bool:
        now = time.time()
        active = status == "active"
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute(
                "SELECT assistant_id, user_id, event_created FROM assistant_billing "
                "WHERE stripe_subscription_id = ?", (subscription_id,)).fetchone()
            if not row:
                c.execute("COMMIT")
                return False
            if event_created < row["event_created"]:
                c.execute("COMMIT")
                return True
            c.execute("UPDATE assistant_billing SET status = ?, event_created = ?, updated_at = ? "
                      "WHERE stripe_subscription_id = ?", (status, event_created, now, subscription_id))
            c.execute("UPDATE assistants SET active = ?, updated_at = ? WHERE id = ? AND user_id = ?",
                      (int(active), now, row["assistant_id"], row["user_id"]))
            c.execute("COMMIT")
        return True
