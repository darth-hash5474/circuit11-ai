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
from datetime import datetime, timezone
from pathlib import Path

from . import access, mfa
from .catalog import LOCKED_GUARDRAILS, Build, quote, validate
from .crypto import Cipher
from .migrations import migrate

MFA_REQUIRED_MESSAGE = "Enter your authenticator code to unlock operator tools."
SESSION_TTL_S = 30 * 24 * 3600
MAX_ASSISTANTS = 25
MIN_PASSWORD = 10
MAX_PASSWORD = 200
RESET_TTL_S = 30 * 60      # a password reset link works for 30 minutes
VERIFY_TTL_S = 24 * 3600   # an email confirmation link works for 24 hours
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
    updated_at REAL NOT NULL,
    paid_via TEXT
);
CREATE TABLE IF NOT EXISTS link_payments (
    session_id TEXT PRIMARY KEY,
    created_at REAL NOT NULL,
    slug TEXT NOT NULL,
    email TEXT,
    customer_id TEXT,
    subscription_id TEXT,
    assistant_id TEXT,
    amount_cents INTEGER,
    outcome TEXT NOT NULL,
    note TEXT
);
CREATE TABLE IF NOT EXISTS password_resets (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS email_verifications (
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
CREATE TABLE IF NOT EXISTS beta_waitlist (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    assistant_id TEXT NOT NULL REFERENCES assistants(id) ON DELETE CASCADE,
    integration_id TEXT NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (user_id, assistant_id, integration_id)
);
CREATE TABLE IF NOT EXISTS mfa_secrets (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    secret_enc BLOB NOT NULL,
    confirmed_at REAL,
    last_step INTEGER NOT NULL DEFAULT 0,
    failures INTEGER NOT NULL DEFAULT 0,
    locked_until REAL NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS mfa_recovery_codes (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    code_hash TEXT NOT NULL,
    used_at REAL,
    PRIMARY KEY (user_id, code_hash)
);
"""


# Columns added after the first release. CREATE TABLE IF NOT EXISTS never changes a table that
# already exists, so older databases get these added on startup. Add new columns here too.
ADDED_COLUMNS = {
    "assistant_billing": {"amount_cents": "INTEGER", "paid_via": "TEXT"},   # paid_via: 'web' or 'link' 
    "sessions": {"mfa_at": "REAL"},      # when this login last entered an authenticator code
    "users": {"email_verified_at": "REAL"},   # when the person proved they own the address (NULL = not yet)
}


def upgrade_old_tables(c) -> None:
    for table, columns in ADDED_COLUMNS.items():
        have = {r[1] for r in c.execute(f"PRAGMA table_info({table})")}
        for name, kind in columns.items():
            if name not in have:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
                if (table, name) == ("users", "email_verified_at"):
                    # Accounts that exist when this column first appears were never checked and can't be checked
                    # now, so they count as verified rather than being locked out. Later sign-ups start unverified.
                    c.execute("UPDATE users SET email_verified_at = created_at")


def payment_flags(status: str | None, paid_via: str | None) -> dict:
    """Where an assistant was paid for, and whether either way of paying is still open.

    One assistant is paid for once. After it is paid (by the website checkout or by a payment link), the
    other way is closed too: `can_pay_web` and `can_pay_link` both go false."""
    paid = status == "active"
    return {"paid": paid,
            "paid_web": paid and paid_via != "link",       # older rows without paid_via were website checkouts
            "paid_link": paid and paid_via == "link",
            "can_pay_web": not paid,
            "can_pay_link": not paid}


class AccountError(ValueError):
    """Something the user can fix; the message is safe to show."""


# --------------------------------------------------------------------------- passwords
def _scrypt_n() -> int:
    return int(os.environ.get("DESKFLYAI_SCRYPT_N") or 2 ** 15)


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
        self.cipher = Cipher.from_env(self.path.parent)
        with self._conn(schema_setup=True) as c:
            c.executescript(SCHEMA)
            upgrade_old_tables(c)
            migrate(c)
            self._add_exempt_ledger_columns(c)
            c.execute("UPDATE assistants SET active = 0 WHERE NOT EXISTS "
                      "(SELECT 1 FROM assistant_billing b WHERE b.assistant_id = assistants.id AND b.status = 'active')")
        self.sync_operator_memberships()

    @staticmethod
    def _add_exempt_ledger_columns(c) -> None:
        """credit_ledger is created by a migration, so its later columns are added here (after migrate()).
        An exempt run is a row with delta 0 (the balance never moves), exempt = 1, and exempt_amount = the
        credits a normal customer would have been charged for the same run."""
        have = {r[1] for r in c.execute("PRAGMA table_info(credit_ledger)")}
        for name, kind in (("exempt", "INTEGER NOT NULL DEFAULT 0"), ("exempt_amount", "INTEGER NOT NULL DEFAULT 0")):
            if name not in have:
                c.execute(f"ALTER TABLE credit_ledger ADD COLUMN {name} {kind}")

    @classmethod
    def from_env(cls) -> "Store":
        root = Path(__file__).resolve().parent.parent
        return cls(Path(os.environ.get("DESKFLYAI_DATA_DIR") or root / "data") / "shelf.db")

    def _conn(self, *, schema_setup: bool = False) -> sqlite3.Connection:
        c = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys = ON")
        if not schema_setup:
            # active_memberships: hides a locked operator's rows (see shelf/access.py). Not installed while
            # the schema is being created or migrated, because SQLite re-checks every view on ALTER TABLE.
            access.install(c)
        return c

    def sync_operator_memberships(self) -> None:
        """Grant the configured operator access to every workspace without exposing a public admin route."""
        email = normalize_email(os.environ.get("DESKFLYAI_OPERATOR_EMAIL", ""))
        if not email:
            return
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            user = c.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
            if user:
                for workspace in c.execute("SELECT id FROM workspaces").fetchall():
                    inserted = c.execute(
                        "INSERT OR IGNORE INTO memberships (workspace_id, user_id, role, created_at) "
                        "VALUES (?, ?, 'operator', ?)",
                        (workspace["id"], user["id"], time.time()),
                    ).rowcount
                    if inserted:
                        self._write_audit(c, workspace["id"], user["id"], "membership.added",
                                          "membership", str(user["id"]), {"role": "operator"})
            c.execute("COMMIT")

    @staticmethod
    def _workspace_roles(c, user_id: int, workspace_id: int) -> set[str]:
        rows = c.execute(
            "SELECT role FROM active_memberships WHERE user_id = ? AND workspace_id = ?",
            (user_id, workspace_id),
        ).fetchall()
        return {row["role"] for row in rows}

    def roles(self, user_id: int, workspace_id: int) -> set[str]:
        with self._conn() as c:
            return self._workspace_roles(c, user_id, workspace_id)

    def is_operator(self, user_id: int) -> bool:
        """Platform operator: holds the operator role (granted from DESKFLYAI_OPERATOR_EMAIL)."""
        with self._conn() as c:
            return c.execute("SELECT 1 FROM memberships WHERE user_id = ? AND role = 'operator' LIMIT 1",
                             (user_id,)).fetchone() is not None

    def owner_ids(self, workspace_id: int) -> set[int]:
        with self._conn() as c:
            rows = c.execute("SELECT user_id FROM memberships WHERE workspace_id = ? AND role = 'client_owner'",
                             (workspace_id,)).fetchall()
        return {r["user_id"] for r in rows}

    def all_workspace_ids(self) -> list[int]:
        with self._conn() as c:
            return [r["id"] for r in c.execute("SELECT id FROM workspaces ORDER BY id").fetchall()]

    def create_managed_workspace(self, operator_id: int, name: str, owner_email: str,
                                 require_verified: bool = False) -> tuple[int, bool]:
        """Operator onboarding: a managed client workspace plus its client owner. Returns (id, new account?).

        A new owner account gets an unusable random password; they choose their own through the
        password-reset email the web layer sends."""
        name = " ".join((name or "").split())[:80]
        if not name:
            raise AccountError("Give the client workspace a name.")
        email = normalize_email(owner_email)
        if len(email) > 254 or not EMAIL_RE.match(email):
            raise AccountError("Enter the client owner's email address.")
        if not self.is_operator(operator_id):
            raise AccountError("Only the platform operator can create client workspaces.")
        created_account = False
        with self._conn() as c:
            existing = c.execute("SELECT id, email_verified_at FROM users WHERE email = ?", (email,)).fetchone()
        if existing:
            if require_verified and not existing["email_verified_at"]:
                raise AccountError("That email already has an account that hasn't confirmed its address. "
                                   "Ask the owner to confirm it first, or use a different email.")
            owner_id = existing["id"]
        else:
            owner_id = self.create_user(email, secrets.token_urlsafe(32))
            created_account = True
        now = time.time()
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            wid = c.execute("INSERT INTO workspaces (name, managed_by_operator, created_by, created_at) "
                            "VALUES (?, 1, ?, ?)", (name, owner_id, now)).lastrowid
            c.execute("INSERT INTO memberships (workspace_id, user_id, role, created_at) VALUES (?, ?, 'client_owner', ?)",
                      (wid, owner_id, now))
            self._write_audit(c, wid, operator_id, "workspace.created", "workspace", str(wid), {"managed": True})
            c.execute("COMMIT")
        self.sync_operator_memberships()
        with self._conn() as c:
            c.execute("INSERT OR IGNORE INTO memberships (workspace_id, user_id, role, created_at) "
                      "VALUES (?, ?, 'operator', ?)", (wid, operator_id, now))
        return wid, created_account

    def workspace_id_for_user(self, user_id: int) -> int | None:
        with self._conn() as c:
            row = c.execute(
                "SELECT workspace_id FROM active_memberships WHERE user_id = ? "
                "ORDER BY CASE role WHEN 'client_owner' THEN 0 WHEN 'operator' THEN 1 ELSE 2 END, "
                "workspace_id LIMIT 1",
                (user_id,),
            ).fetchone()
        return int(row["workspace_id"]) if row else None

    @staticmethod
    def _writable_workspace_id(c, user_id: int) -> int | None:
        row = c.execute(
            "SELECT workspace_id FROM active_memberships WHERE user_id = ? "
            "AND role IN ('client_owner', 'operator') "
            "ORDER BY CASE role WHEN 'client_owner' THEN 0 ELSE 1 END, workspace_id LIMIT 1",
            (user_id,),
        ).fetchone()
        return int(row["workspace_id"]) if row else None

    def workspace_id_for_assistant(self, user_id: int, assistant_id: str) -> int | None:
        with self._conn() as c:
            row = c.execute(
                "SELECT workspace_id FROM assistants WHERE id = ? AND EXISTS "
                "(SELECT 1 FROM active_memberships m WHERE m.workspace_id = assistants.workspace_id "
                "AND m.user_id = ?)",
                (assistant_id, user_id),
            ).fetchone()
        return int(row["workspace_id"]) if row else None

    def owns_assistant(self, user_id: int, assistant_id: str) -> bool:
        with self._conn() as c:
            return c.execute(
                "SELECT 1 FROM assistants a WHERE a.id = ? AND a.user_id = ? AND EXISTS "
                "(SELECT 1 FROM memberships m WHERE m.workspace_id = a.workspace_id "
                "AND m.user_id = ? AND m.role = 'client_owner')",
                (assistant_id, user_id, user_id),
            ).fetchone() is not None

    def can_manage_assistant(self, user_id: int, assistant_id: str) -> bool:
        with self._conn() as c:
            return c.execute(
                "SELECT 1 FROM assistants a WHERE a.id = ? AND EXISTS "
                "(SELECT 1 FROM active_memberships m WHERE m.workspace_id = a.workspace_id "
                "AND m.user_id = ? AND m.role IN ('client_owner', 'operator'))",
                (assistant_id, user_id),
            ).fetchone() is not None

    def list_workspaces(self, user_id: int) -> list[dict]:
        with self._conn() as c:
            rows = c.execute(
                "SELECT w.id, w.name, w.subscription_tier, w.managed_by_operator, "
                "group_concat(m.role) AS roles "
                "FROM workspaces w JOIN active_memberships m ON m.workspace_id = w.id "
                "WHERE m.user_id = ? GROUP BY w.id ORDER BY w.id",
                (user_id,),
            ).fetchall()
        return [
            {**dict(row), "managed_by_operator": bool(row["managed_by_operator"]),
             "roles": row["roles"].split(",")}
            for row in rows
        ]

    def list_members(self, actor_user_id: int, workspace_id: int) -> list[dict] | None:
        with self._conn() as c:
            if not self._workspace_roles(c, actor_user_id, workspace_id):
                return None
            rows = c.execute(
                "SELECT u.id, u.email, m.role, m.created_at FROM memberships m "
                "JOIN users u ON u.id = m.user_id WHERE m.workspace_id = ? "
                "ORDER BY u.email, m.role",
                (workspace_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def add_member(self, actor_user_id: int, workspace_id: int, email: str, role: str,
                   require_verified: bool = False) -> bool:
        if role not in {"operator", "client_owner", "client_reviewer"}:
            raise AccountError("Choose a valid workspace role.")
        email = normalize_email(email)
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            actor_roles = self._workspace_roles(c, actor_user_id, workspace_id)
            if not actor_roles or not ({"client_owner", "operator"} & actor_roles):
                c.execute("ROLLBACK")
                return False
            if role == "operator" and "operator" not in actor_roles:
                c.execute("ROLLBACK")
                raise AccountError("Only the platform operator can add an operator.")
            if "operator" not in actor_roles and role != "client_reviewer":
                c.execute("ROLLBACK")
                raise AccountError("Workspace owners can add client reviewers only.")
            member = c.execute("SELECT id, email_verified_at FROM users WHERE email = ?", (email,)).fetchone()
            if not member:
                c.execute("ROLLBACK")
                raise AccountError("That email doesn't have an account yet.")
            if require_verified and not member["email_verified_at"]:
                # An email address is what grants access here, so it has to be proven to belong to that person.
                c.execute("ROLLBACK")
                raise AccountError("That person hasn't confirmed their email address yet. Ask them to open the "
                                   "confirmation link we emailed them, then try again.")
            inserted = c.execute(
                "INSERT OR IGNORE INTO memberships (workspace_id, user_id, role, created_at) "
                "VALUES (?, ?, ?, ?)",
                (workspace_id, member["id"], role, time.time()),
            ).rowcount
            if inserted:
                self._write_audit(
                    c, workspace_id, actor_user_id, "membership.added", "membership",
                    str(member["id"]), {"role": role},
                )
            c.execute("COMMIT")
        return True

    @staticmethod
    def _write_audit(c, workspace_id: int, actor_user_id: int | None, action: str,
                     entity_type: str, entity_id: str | None, details: dict | None = None) -> None:
        c.execute(
            "INSERT INTO audit_log (workspace_id, actor_user_id, action, entity_type, entity_id, "
            "details_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (workspace_id, actor_user_id, action, entity_type, entity_id,
             json.dumps(details or {}, separators=(",", ":"), sort_keys=True), time.time()),
        )

    def log_audit(self, actor_user_id: int | None, workspace_id: int, action: str,
                  entity_type: str, entity_id: str | None, details: dict | None = None) -> None:
        with self._conn() as c:
            self._write_audit(c, workspace_id, actor_user_id, action, entity_type, entity_id, details)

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
                c.execute("BEGIN IMMEDIATE")
                last_user_id = c.execute(
                    "SELECT MAX(value) FROM ("
                    "SELECT COALESCE(MAX(id), 0) AS value FROM users "
                    "UNION ALL SELECT COALESCE(MAX(actor_user_id), 0) AS value FROM audit_log)"
                ).fetchone()[0]
                user_id = last_user_id + 1
                c.execute(
                    "INSERT INTO users (id, email, password_hash, created_at) VALUES (?, ?, ?, ?)",
                    (user_id, email, hash_password(password), time.time()),
                )
                workspace_id = c.execute(
                    "INSERT INTO workspaces (name, created_by, created_at) VALUES (?, ?, ?)",
                    ("My workspace", user_id, time.time()),
                ).lastrowid
                c.execute(
                    "INSERT INTO memberships (workspace_id, user_id, role, created_at) "
                    "VALUES (?, ?, 'client_owner', ?)",
                    (workspace_id, user_id, time.time()),
                )
                self._write_audit(c, workspace_id, user_id, "workspace.created",
                                  "workspace", str(workspace_id))
                c.execute("COMMIT")
            self.sync_operator_memberships()
            return user_id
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
            row = c.execute(
                "SELECT id, email FROM users WHERE id = ?", (user_id,)
            ).fetchone()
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
            c.execute("BEGIN IMMEDIATE")
            # Only workspaces this person solely owns; a managed client's workspace survives its operator.
            workspace_ids = [row["id"] for row in c.execute(
                "SELECT w.id FROM workspaces w WHERE w.created_by = ? AND NOT EXISTS (SELECT 1 FROM memberships m "
                "WHERE m.workspace_id = w.id AND m.role = 'client_owner' AND m.user_id != ?)", (user_id, user_id)
            ).fetchall()]
            deleted = c.execute("DELETE FROM users WHERE id = ?", (user_id,)).rowcount == 1
            if deleted:
                c.executemany("DELETE FROM workspaces WHERE id = ?", ((wid,) for wid in workspace_ids))
            c.execute("COMMIT")
        return deleted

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
            # Opening the reset link also proves they own the inbox, so the address counts as confirmed.
            c.execute("UPDATE users SET password_hash = ?, email_verified_at = COALESCE(email_verified_at, ?) "
                      "WHERE id = ?", (hash_password(password), time.time(), row["user_id"]))
            c.execute("DELETE FROM sessions WHERE user_id = ?", (row["user_id"],))
            c.execute("DELETE FROM password_resets WHERE user_id = ?", (row["user_id"],))
        return row["user_id"]

    # ----------------------------------------------------------------- email confirmation
    def is_email_verified(self, user_id: int) -> bool:
        with self._conn() as c:
            row = c.execute("SELECT email_verified_at FROM users WHERE id = ?", (user_id,)).fetchone()
        return bool(row and row["email_verified_at"])

    def mark_email_verified(self, user_id: int) -> None:
        """Record that this person proved they own the address. Only the first time counts."""
        with self._conn() as c:
            c.execute("UPDATE users SET email_verified_at = COALESCE(email_verified_at, ?) WHERE id = ?",
                      (time.time(), user_id))

    def create_email_verification(self, user_id: int) -> tuple[str, str] | None:
        """(email, one-time token) for an account that still has to confirm its address, or None if it already has.
        Only the token's hash is stored, and asking again replaces the earlier link."""
        with self._conn() as c:
            row = c.execute("SELECT id, email, email_verified_at FROM users WHERE id = ?", (user_id,)).fetchone()
            if not row or row["email_verified_at"]:
                return None
            token = secrets.token_urlsafe(32)
            c.execute("DELETE FROM email_verifications WHERE user_id = ? OR expires_at < ?", (user_id, time.time()))
            c.execute("INSERT INTO email_verifications (token_hash, user_id, expires_at) VALUES (?, ?, ?)",
                      (hashlib.sha256(token.encode()).hexdigest(), user_id, time.time() + VERIFY_TTL_S))
        return row["email"], token

    def verify_email(self, token: str) -> int:
        """Use a confirmation link: mark the address as confirmed and use up the link. Returns the user id."""
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT user_id FROM email_verifications WHERE token_hash = ? AND expires_at > ?",
                            (hashlib.sha256((token or "").encode()).hexdigest(), time.time())).fetchone()
            if not row:
                c.execute("COMMIT")
                raise AccountError("This confirmation link has expired or was already used. "
                                   "Log in and ask for a new one.")
            c.execute("UPDATE users SET email_verified_at = COALESCE(email_verified_at, ?) WHERE id = ?",
                      (time.time(), row["user_id"]))
            c.execute("DELETE FROM email_verifications WHERE user_id = ?", (row["user_id"],))
            c.execute("COMMIT")
        return row["user_id"]

    # ----------------------------------------------------------------- sessions
    def create_session(self, user_id: int) -> str:
        token = secrets.token_urlsafe(32)
        with self._conn() as c:
            c.execute("DELETE FROM sessions WHERE expires_at < ?", (time.time(),))
            # A new login takes back every earlier authenticator unlock for this user, so the unlock (and the
            # billing exemption that rides on it) only ever belongs to the login that just entered a code.
            relocked = c.execute("UPDATE sessions SET mfa_at = NULL WHERE user_id = ? AND mfa_at IS NOT NULL",
                                 (user_id,)).rowcount
            c.execute("INSERT INTO sessions (token_hash, user_id, expires_at) VALUES (?, ?, ?)",
                      (hashlib.sha256(token.encode()).hexdigest(), user_id, time.time() + SESSION_TTL_S))
        if relocked:
            self._mfa_audit(user_id, "mfa.relocked_by_new_login", {"sessions": relocked})
        return token

    def user_for(self, token: str | None) -> dict | None:
        """The user behind a session cookie.

        This is the only way a request becomes a user, so it is also where an operator who has not
        entered their authenticator code is marked locked for the rest of the request. From then on
        every access check (active_memberships) treats them as an ordinary member."""
        access.set_locked_operator(None)
        access.set_session(None)
        if not token:
            return None
        with self._conn() as c:
            row = c.execute(
                "SELECT u.id, u.email, s.mfa_at, EXISTS (SELECT 1 FROM memberships m "
                "WHERE m.user_id = u.id AND m.role = 'operator') AS is_operator "
                "FROM sessions s JOIN users u ON u.id = s.user_id "
                "WHERE s.token_hash = ? AND s.expires_at > ?",
                (hashlib.sha256(token.encode()).hexdigest(), time.time())).fetchone()
        if not row:
            return None
        if row["is_operator"] and self.mfa_required() and not (
                row["mfa_at"] and time.time() - row["mfa_at"] < self._mfa_window_s()):
            access.set_locked_operator(row["id"])
        access.set_session(row["id"], hashlib.sha256(token.encode()).hexdigest())
        return {"id": row["id"], "email": row["email"]}

    # ----------------------------------------------------------------- staff sign-in (circuit11.com bridge)
    def use_sso_token(self, jti: str, exp: float, now: float | None = None) -> bool:
        """Mark a bridge token used. False if it was already used, so a token works exactly once."""
        now = now or time.time()
        with self._conn() as c:
            c.execute("CREATE TABLE IF NOT EXISTS sso_used (jti TEXT PRIMARY KEY, exp REAL NOT NULL)")
            c.execute("DELETE FROM sso_used WHERE exp < ?", (now - 60,))
            return c.execute("INSERT OR IGNORE INTO sso_used (jti, exp) VALUES (?, ?)", (jti, exp)).rowcount == 1

    def staff_session(self, email: str, sx: float, now: float | None = None) -> tuple[str, int]:
        """Start the operator's session after a valid bridge token. Returns (session token, seconds it lasts).

        The account is created on first use with a random password nobody knows. The session lasts as long as the
        authenticator unlock would (DESKFLYAI_MFA_WINDOW_S, 4 hours by default), and never past the access key's
        expiry, and it is already unlocked for operator powers: the emailed code and the access key were the factors."""
        now = now or time.time()
        email = normalize_email(email)
        with self._conn() as c:
            row = c.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
        user_id = row["id"] if row else self.create_user(email, secrets.token_urlsafe(32))
        self.mark_email_verified(user_id)   # the emailed code on circuit11.com already proved this address
        self.sync_operator_memberships()
        ttl = max(0, int(min(self._mfa_window_s(), float(sx) - now)))
        token = secrets.token_urlsafe(32)
        with self._conn() as c:
            c.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))
            c.execute("UPDATE sessions SET mfa_at = NULL WHERE user_id = ? AND mfa_at IS NOT NULL", (user_id,))
            c.execute("INSERT INTO sessions (token_hash, user_id, expires_at, mfa_at) VALUES (?, ?, ?, ?)",
                      (hashlib.sha256(token.encode()).hexdigest(), user_id, now + ttl, now))
        self._mfa_audit(user_id, "staff.signed_in_via_devforgeict", {})
        return token, ttl

    # ----------------------------------------------------------------- authenticator (operator step-up)
    # The password gets you a session. The authenticator code unlocks operator powers on that
    # session for MFA_WINDOW_S, then the operator is asked again. Logging out ends it immediately.
    @staticmethod
    def mfa_required() -> bool:
        return os.environ.get("DESKFLYAI_REQUIRE_OPERATOR_MFA", "1") != "0"

    @staticmethod
    def _mfa_window_s() -> int:
        return int(os.environ.get("DESKFLYAI_MFA_WINDOW_S") or 4 * 3600)

    MFA_MAX_FAILURES = 5
    MFA_LOCK_S = 15 * 60

    def _mfa_audit(self, user_id: int, action: str, details: dict | None = None) -> None:
        """Audit rows need a workspace; use the person's own, so the entry sits in their history."""
        self.log_audit(user_id, self.workspace_id_for_user(user_id) or 0, action, "user", str(user_id), details)

    def mfa_status(self, user_id: int) -> dict:
        with self._conn() as c:
            row = c.execute("SELECT confirmed_at, locked_until FROM mfa_secrets WHERE user_id = ?", (user_id,)).fetchone()
            left = c.execute("SELECT COUNT(*) FROM mfa_recovery_codes WHERE user_id = ? AND used_at IS NULL",
                             (user_id,)).fetchone()[0]
        enrolled = bool(row and row["confirmed_at"])
        return {"enrolled": enrolled, "pending": bool(row and not row["confirmed_at"]),
                "recovery_codes_left": left if enrolled else 0,
                "locked_for_s": max(0, int(row["locked_until"] - time.time())) if row else 0}

    def mfa_begin(self, user_id: int, email: str) -> dict:
        """Start enrollment: make a fresh secret (replacing an unfinished one). The caller has already
        re-checked the password, so a stolen session alone can't enroll the thief's own phone."""
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT confirmed_at FROM mfa_secrets WHERE user_id = ?", (user_id,)).fetchone()
            if row and row["confirmed_at"]:
                c.execute("COMMIT")
                raise AccountError("An authenticator is already set up on this account.")
            secret = mfa.new_secret()
            c.execute("INSERT OR REPLACE INTO mfa_secrets (user_id, secret_enc, created_at) VALUES (?, ?, ?)",
                      (user_id, self.cipher.encrypt(secret), time.time()))
            c.execute("COMMIT")
        return {"secret": secret, "otpauth_uri": mfa.provisioning_uri(secret, email)}

    def _mfa_attempt(self, user_id: int, token: str | None, code: str, *, enrolling: bool) -> list[str]:
        """Check a code. Success unlocks this session (and, when enrolling, returns the recovery codes).
        Raises AccountError for anything the person can fix; wrong guesses are counted and lock the
        account for MFA_LOCK_S after MFA_MAX_FAILURES in a row."""
        now = time.time()
        problem, recovery, used_recovery = None, [], False
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT * FROM mfa_secrets WHERE user_id = ?", (user_id,)).fetchone()
            if not row or bool(row["confirmed_at"]) == enrolling:
                problem = ("Start the authenticator setup first." if enrolling
                           else "Set up your authenticator first.")
            elif row["locked_until"] > now:
                problem = f"Too many wrong codes. Try again in {int((row['locked_until'] - now) // 60) + 1} minutes."
            else:
                secret = self.cipher.decrypt(row["secret_enc"])
                step = mfa.match(secret, code, now, row["last_step"])
                if step is None and not enrolling:
                    digest = mfa.hash_recovery(code)
                    if digest and c.execute("UPDATE mfa_recovery_codes SET used_at = ? "
                                            "WHERE user_id = ? AND code_hash = ? AND used_at IS NULL",
                                            (now, user_id, digest)).rowcount:
                        used_recovery = True
                if step is None and not used_recovery:
                    failures = row["failures"] + 1
                    locked = now + self.MFA_LOCK_S if failures >= self.MFA_MAX_FAILURES else 0
                    c.execute("UPDATE mfa_secrets SET failures = ?, locked_until = ? WHERE user_id = ?",
                              (0 if locked else failures, locked, user_id))
                    problem = "That code isn't right. Check the time on your phone and try the newest code."
                else:
                    c.execute("UPDATE mfa_secrets SET failures = 0, locked_until = 0, last_step = ?, "
                              "confirmed_at = COALESCE(confirmed_at, ?) WHERE user_id = ?",
                              (step if step is not None else row["last_step"], now, user_id))
                    if enrolling:
                        recovery = mfa.new_recovery_codes()
                        c.execute("DELETE FROM mfa_recovery_codes WHERE user_id = ?", (user_id,))
                        c.executemany("INSERT INTO mfa_recovery_codes (user_id, code_hash) VALUES (?, ?)",
                                      [(user_id, mfa.hash_recovery(r)) for r in recovery])
                    if token:
                        c.execute("UPDATE sessions SET mfa_at = ? WHERE token_hash = ?",
                                  (now, hashlib.sha256(token.encode()).hexdigest()))
            c.execute("COMMIT")      # committed before raising, so a wrong guess still counts
        if problem:
            self._mfa_audit(user_id, "mfa.failed" if "isn't right" in problem else "mfa.refused")
            raise AccountError(problem)
        self._mfa_audit(user_id, "mfa.enrolled" if enrolling else
                        ("mfa.recovery_code_used" if used_recovery else "mfa.unlocked"))
        return recovery

    def mfa_confirm(self, user_id: int, token: str | None, code: str) -> list[str]:
        """Finish enrollment with the first code from the app. Returns the recovery codes, shown once."""
        return self._mfa_attempt(user_id, token, code, enrolling=True)

    def mfa_verify(self, user_id: int, token: str | None, code: str) -> None:
        """Unlock operator powers on this session with an authenticator code or a recovery code."""
        self._mfa_attempt(user_id, token, code, enrolling=False)

    def operator_unlocked(self, token: str | None) -> bool:
        """True when this session may use operator powers: it entered a code recently (or the
        requirement is switched off with DESKFLYAI_REQUIRE_OPERATOR_MFA=0, for local development)."""
        if not self.mfa_required():
            return True
        if not token:
            return False
        with self._conn() as c:
            row = c.execute("SELECT mfa_at FROM sessions WHERE token_hash = ? AND expires_at > ?",
                            (hashlib.sha256(token.encode()).hexdigest(), time.time())).fetchone()
        return bool(row and row["mfa_at"] and time.time() - row["mfa_at"] < self._mfa_window_s())

    def billing_exempt(self, user_id: int | None, now: float | None = None) -> bool:
        """The ONE place that decides whether a run is free. True only for a platform operator whose current
        session has entered an authenticator code within the unlock window.

        Every payment or credit check goes through here (reserve_workspace_credit, reserve_test_drive); nothing
        else decides it. It fails closed:
          * the session is the one this request logged in with (set in user_for), never a header, cookie value,
            query string or body field from the client;
          * it is re-read from the database on every call, so a logout, an expired session or window, a new
            login (create_session clears earlier unlocks) or a removed operator role takes effect on the very
            next check, even in the middle of a request;
          * with DESKFLYAI_REQUIRE_OPERATOR_MFA=0 nobody is unlocked by a code, so nobody is exempt;
          * anything unexpected (no user, no session, another user's session) is False."""
        if user_id is None or not self.mfa_required():
            return False
        token = access.API_TOKEN.get()
        if token and token[0] == user_id:
            # A bearer-token request. It is exempt only through the token's own explicit billing:exempt scope,
            # re-read from the database now (revoked, expired, or a lost operator role all mean False).
            # Holding an unlocked cookie session elsewhere never matters here: this request has none.
            from .tokens import grants_billing_exemption
            return grants_billing_exemption(self, user_id, token[1], time.time() if now is None else now)
        session = access.SESSION.get()
        if not session or session[0] != user_id:
            return False
        now = time.time() if now is None else now
        with self._conn() as c:
            row = c.execute(
                "SELECT s.mfa_at FROM sessions s WHERE s.token_hash = ? AND s.user_id = ? AND s.expires_at > ? "
                "AND EXISTS (SELECT 1 FROM main.memberships m WHERE m.user_id = s.user_id AND m.role = 'operator')",
                (session[1], user_id, now)).fetchone()
        return bool(row and row["mfa_at"] and 0 <= now - row["mfa_at"] < self._mfa_window_s())

    @staticmethod
    def _utc_day(now: float | None = None) -> str:
        return datetime.fromtimestamp(time.time() if now is None else now, timezone.utc).date().isoformat()

    @staticmethod
    def _day_start(day: str) -> float:
        return datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()

    def test_drive_limit(self, user_id: int) -> int:
        """Return the higher daily test allowance when the account has an active paid assistant."""
        with self._conn() as c:
            paid = c.execute(
                "SELECT 1 FROM assistants a JOIN assistant_billing b ON b.assistant_id = a.id "
                "WHERE a.user_id = ? AND b.status IN ('active', 'past_due') LIMIT 1",
                (user_id,),
            ).fetchone()
        return 200 if paid else 30

    def test_drive_usage(self, user_id: int, now: float | None = None) -> dict:
        day = self._utc_day(now)
        with self._conn() as c:
            used = c.execute(
                "SELECT COUNT(*) FROM test_drive_reservations "
                "WHERE user_id = ? AND day = ? AND status IN ('reserved', 'completed')",
                (user_id, day),
            ).fetchone()[0]
        limit = self.test_drive_limit(user_id)
        return {"used": used, "limit": limit, "remaining": max(0, limit - used),
                "exempt": self.billing_exempt(user_id)}

    def reserve_test_drive(self, user_id: int, request_id: str, limit: int,
                           now: float | None = None) -> str:
        """Reserve an account's daily test message atomically and reject duplicate request IDs."""
        now = time.time() if now is None else now
        day = self._utc_day(now)
        exempt = self.billing_exempt(user_id)       # decided before the write transaction opens
        bypassed = None
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            existing = c.execute(
                "SELECT status FROM test_drive_reservations WHERE user_id = ? AND request_id = ?",
                (user_id, request_id),
            ).fetchone()
            if existing:
                c.execute("COMMIT")
                return "duplicate"
            used = c.execute(
                "SELECT COUNT(*) FROM test_drive_reservations "
                "WHERE user_id = ? AND day = ? AND status IN ('reserved', 'completed')",
                (user_id, day),
            ).fetchone()[0]
            if used >= limit:
                if not exempt:
                    c.execute("COMMIT")
                    return "limited"
                bypassed = {"request_id": request_id, "used_today": used, "daily_limit": limit}
            c.execute(
                "INSERT INTO test_drive_reservations (user_id, request_id, day, status, created_at) "
                "VALUES (?, ?, ?, 'reserved', ?)",
                (user_id, request_id, day, now),
            )
            c.execute("COMMIT")
        if bypassed:
            self._mfa_audit(user_id, "billing.exempt_test_drive", bypassed)
        return "reserved"

    def finish_test_drive(self, user_id: int, request_id: str, success: bool) -> bool:
        status = "completed" if success else "refunded"
        with self._conn() as c:
            return c.execute(
                "UPDATE test_drive_reservations SET status = ? "
                "WHERE user_id = ? AND request_id = ? AND status = 'reserved'",
                (status, user_id, request_id),
            ).rowcount == 1

    def reserve_api_usage(self, user_id: int, request_id: str, reserve_usd: float,
                          daily_limit_usd: float, now: float | None = None,
                          workspace_id: int | None = None) -> str:
        """Reserve per-account daily spend atomically before an AI call."""
        now = time.time() if now is None else now
        day = self._utc_day(now)
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            existing = c.execute(
                "SELECT 1 FROM api_usage_reservations WHERE user_id = ? AND request_id = ?",
                (user_id, request_id),
            ).fetchone()
            if existing or c.execute(
                "SELECT 1 FROM api_usage_logs WHERE request_id = ?", (request_id,)
            ).fetchone():
                c.execute("COMMIT")
                return "duplicate"
            if workspace_id is not None:
                member = c.execute(
                    "SELECT 1 FROM active_memberships WHERE workspace_id = ? AND user_id = ? LIMIT 1",
                    (workspace_id, user_id),
                ).fetchone()
                if not member:
                    c.execute("ROLLBACK")
                    return "limited"
                spent = c.execute(
                    "SELECT COALESCE(SUM(cost_usd), 0) FROM api_usage_logs "
                    "WHERE workspace_id = ? AND created_at >= ?",
                    (workspace_id, self._day_start(day)),
                ).fetchone()[0]
                reserved = c.execute(
                    "SELECT COALESCE(SUM(reserved_usd), 0) FROM api_usage_reservations "
                    "WHERE workspace_id = ? AND day = ?",
                    (workspace_id, day),
                ).fetchone()[0]
            else:
                spent = c.execute(
                    "SELECT COALESCE(SUM(cost_usd), 0) FROM api_usage_logs "
                    "WHERE user_id = ? AND created_at >= ?",
                    (user_id, self._day_start(day)),
                ).fetchone()[0]
                reserved = c.execute(
                    "SELECT COALESCE(SUM(reserved_usd), 0) FROM api_usage_reservations "
                    "WHERE user_id = ? AND day = ?",
                    (user_id, day),
                ).fetchone()[0]
            if reserve_usd <= 0 or daily_limit_usd < 0 or spent + reserved + reserve_usd > daily_limit_usd:
                c.execute("COMMIT")
                return "limited"
            c.execute(
                "INSERT INTO api_usage_reservations "
                "(user_id, request_id, day, reserved_usd, created_at, workspace_id) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (user_id, request_id, day, reserve_usd, now, workspace_id),
            )
            c.execute("COMMIT")
        return "reserved"

    def reserve_workspace_credit(self, user_id: int, workspace_id: int, request_id: str,
                                 assistant_id: str | None, kind: str = "chat") -> str:
        """Atomically reserve one credit for managed workspaces; legacy workspaces keep their quotas.

        An operator whose session is unlocked (billing_exempt) is not charged: the balance is untouched and a
        ledger row marked exempt records the credit that would have been taken, plus an audit row."""
        exempt = self.billing_exempt(user_id)       # decided before the write transaction opens
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            workspace = c.execute(
                "SELECT message_credits_remaining, managed_by_operator FROM workspaces WHERE id = ? "
                "AND EXISTS (SELECT 1 FROM active_memberships m WHERE m.workspace_id = workspaces.id "
                "AND m.user_id = ?)",
                (workspace_id, user_id),
            ).fetchone()
            if not workspace:
                c.execute("ROLLBACK")
                return "limited"
            if not workspace["managed_by_operator"]:
                c.execute("COMMIT")
                return "legacy"
            existing = c.execute(
                "SELECT status FROM execution_reservations WHERE workspace_id = ? AND request_id = ?",
                (workspace_id, request_id),
            ).fetchone()
            if existing:
                c.execute("COMMIT")
                return "duplicate"
            if exempt:
                now = time.time()
                if not c.execute(
                    "INSERT OR IGNORE INTO credit_ledger "
                    "(user_id, workspace_id, delta, reason, request_id, created_at, exempt, exempt_amount) "
                    "VALUES (?, ?, 0, 'execution', ?, ?, 1, 1)",
                    (user_id, workspace_id, request_id, now),
                ).rowcount:
                    c.execute("COMMIT")
                    return "duplicate"
                self._write_audit(c, workspace_id, user_id, "billing.exempt_run", "assistant", assistant_id,
                                  {"request_id": request_id, "kind": kind, "amount_credits": 1,
                                   "balance": workspace["message_credits_remaining"],
                                   "basis": ("operator API token with billing:exempt" if access.API_TOKEN.get()
                                             else "operator session unlocked by authenticator")})
                c.execute("COMMIT")
                return "exempt"
            if workspace["message_credits_remaining"] <= 0:
                c.execute("COMMIT")
                return "limited"
            changed = c.execute(
                "UPDATE workspaces SET message_credits_remaining = message_credits_remaining - 1 "
                "WHERE id = ? AND message_credits_remaining > 0",
                (workspace_id,),
            ).rowcount
            if changed != 1:
                c.execute("ROLLBACK")
                return "limited"
            now = time.time()
            c.execute(
                "INSERT INTO execution_reservations "
                "(user_id, workspace_id, agent_id, request_id, kind, status, created_at) "
                "VALUES (?, ?, ?, ?, ?, 'reserved', ?)",
                (user_id, workspace_id, assistant_id, request_id, kind, now),
            )
            c.execute(
                "INSERT INTO credit_ledger (user_id, workspace_id, delta, reason, request_id, created_at) "
                "VALUES (?, ?, -1, 'execution', ?, ?)",
                (user_id, workspace_id, request_id, now),
            )
            c.execute("COMMIT")
        return "reserved"

    def run_billing(self, workspace_id: int, request_id: str) -> dict:
        """What the ledger says about one run: charged credits, or exempt and how many it would have cost."""
        with self._conn() as c:
            rows = c.execute(
                "SELECT delta, exempt, exempt_amount FROM credit_ledger "
                "WHERE workspace_id = ? AND request_id = ?", (workspace_id, request_id)).fetchall()
        return {"exempt": any(r["exempt"] for r in rows),
                "credits_charged": sum(-r["delta"] for r in rows if r["delta"] < 0),
                "exempt_amount": sum(r["exempt_amount"] for r in rows)}

    def finish_workspace_execution(self, user_id: int, request_id: str, success: bool) -> bool:
        """Settle a reserved credit or issue an idempotent refund after a failed execution."""
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute(
                "SELECT workspace_id, status FROM execution_reservations "
                "WHERE user_id = ? AND request_id = ?",
                (user_id, request_id),
            ).fetchone()
            if not row or row["status"] != "reserved":
                c.execute("COMMIT")
                return False
            if success:
                c.execute(
                    "UPDATE execution_reservations SET status = 'settled', completed_at = ? "
                    "WHERE user_id = ? AND request_id = ? AND status = 'reserved'",
                    (time.time(), user_id, request_id),
                )
            else:
                now = time.time()
                c.execute(
                    "UPDATE execution_reservations SET status = 'refunded', completed_at = ? "
                    "WHERE user_id = ? AND request_id = ? AND status = 'reserved'",
                    (now, user_id, request_id),
                )
                c.execute(
                    "UPDATE workspaces SET message_credits_remaining = message_credits_remaining + 1 "
                    "WHERE id = ?",
                    (row["workspace_id"],),
                )
                c.execute(
                    "INSERT INTO credit_ledger "
                    "(user_id, workspace_id, delta, reason, request_id, created_at) "
                    "VALUES (?, ?, 1, 'refund', ?, ?)",
                    (user_id, row["workspace_id"], request_id, now),
                )
            c.execute("COMMIT")
        return True

    def release_api_usage(self, user_id: int, request_id: str) -> None:
        with self._conn() as c:
            c.execute(
                "DELETE FROM api_usage_reservations WHERE user_id = ? AND request_id = ?",
                (user_id, request_id),
            )

    def record_api_usage(self, user_id: int | None, assistant_id: str | None, request_id: str,
                         model: str, input_tokens: int, output_tokens: int,
                         cache_read_tokens: int, cache_creation_tokens: int,
                         cost_usd: float, kind: str, success: bool = True,
                         workspace_id: int | None = None) -> None:
        """Persist provider usage only; never store the request, reply, or prompt content."""
        now = time.time()
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            c.execute(
                "INSERT OR IGNORE INTO api_usage_logs "
                "(user_id, workspace_id, assistant_id, request_id, model, input_tokens, output_tokens, "
                "cache_read_tokens, cache_creation_tokens, cost_usd, kind, status, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (user_id, workspace_id, assistant_id, request_id, model,
                 max(0, input_tokens), max(0, output_tokens),
                 max(0, cache_read_tokens), max(0, cache_creation_tokens), max(0.0, cost_usd),
                 kind, "success" if success else "failed", now),
            )
            if user_id is not None:
                c.execute("DELETE FROM api_usage_reservations WHERE user_id = ? AND request_id = ?",
                          (user_id, request_id))
            c.execute("COMMIT")

    def request_waitlist(self, email: str, user_id: int | None, integration: str) -> bool:
        email = normalize_email(email)
        if len(email) > 254 or not EMAIL_RE.match(email):
            raise AccountError("Please enter a valid email address.")
        if integration not in {"sms", "calendar", "payments", "other"}:
            raise AccountError("That connection isn't available for the waitlist.")
        with self._conn() as c:
            c.execute(
                "INSERT INTO waitlist_requests (email, user_id, integration, created_at) "
                "VALUES (?, ?, ?, ?) ON CONFLICT(email, integration) DO UPDATE SET "
                "user_id = COALESCE(excluded.user_id, waitlist_requests.user_id), "
                "notified_at = CASE WHEN waitlist_requests.unsubscribed_at IS NOT NULL THEN NULL "
                "ELSE waitlist_requests.notified_at END, unsubscribe_token_hash = NULL, unsubscribed_at = NULL",
                (email, user_id, integration, time.time()),
            )
        return True

    def pending_waitlist(self, integration: str) -> list[dict]:
        with self._conn() as c:
            rows = c.execute(
                "SELECT id, email, integration FROM waitlist_requests "
                "WHERE integration = ? AND notified_at IS NULL AND unsubscribed_at IS NULL ORDER BY id",
                (integration,),
            ).fetchall()
        return [dict(row) for row in rows]

    def issue_waitlist_unsubscribe_token(self, request_id: int) -> str | None:
        token = secrets.token_urlsafe(32)
        with self._conn() as c:
            changed = c.execute(
                "UPDATE waitlist_requests SET unsubscribe_token_hash = ? "
                "WHERE id = ? AND notified_at IS NULL AND unsubscribed_at IS NULL",
                (hashlib.sha256(token.encode()).hexdigest(), request_id),
            ).rowcount
        return token if changed else None

    def mark_waitlist_notified(self, request_id: int) -> bool:
        with self._conn() as c:
            return c.execute(
                "UPDATE waitlist_requests SET notified_at = ? "
                "WHERE id = ? AND notified_at IS NULL AND unsubscribed_at IS NULL",
                (time.time(), request_id),
            ).rowcount == 1

    def unsubscribe_waitlist(self, token: str) -> bool:
        if not token or len(token) > 128:
            return False
        digest = hashlib.sha256(token.encode()).hexdigest()
        with self._conn() as c:
            return c.execute(
                "UPDATE waitlist_requests SET unsubscribed_at = ?, unsubscribe_token_hash = NULL "
                "WHERE unsubscribe_token_hash = ? AND unsubscribed_at IS NULL",
                (time.time(), digest),
            ).rowcount == 1

    def end_session(self, token: str | None) -> None:
        if token:
            with self._conn() as c:
                c.execute("DELETE FROM sessions WHERE token_hash = ?", (hashlib.sha256(token.encode()).hexdigest(),))

    # ----------------------------------------------------------------- the shelf
    @staticmethod
    def _row(r) -> dict:
        return {"id": r["id"], "build": json.loads(r["build_json"]), "active": bool(r["active"]),
                "workspace_id": r["workspace_id"],
                "billing_status": r["billing_status"], "billing_amount_cents": r["billing_amount_cents"],
                "created_at": r["created_at"],
                "updated_at": r["updated_at"]}

    def list_assistants(self, user_id: int) -> list[dict]:
        with self._conn() as c:
            rows = c.execute(
                "SELECT a.*, COALESCE(b.status, 'inactive') AS billing_status, "
                "b.amount_cents AS billing_amount_cents FROM assistants a "
                "LEFT JOIN assistant_billing b ON b.assistant_id = a.id "
                "WHERE EXISTS (SELECT 1 FROM active_memberships m "
                "WHERE m.workspace_id = a.workspace_id AND m.user_id = ?) "
                "ORDER BY a.updated_at DESC", (user_id,)).fetchall()
        return [self._row(r) for r in rows]

    def get_assistant(self, user_id: int, aid: str) -> dict | None:
        with self._conn() as c:
            r = c.execute(
                "SELECT a.*, COALESCE(b.status, 'inactive') AS billing_status, "
                "b.amount_cents AS billing_amount_cents FROM assistants a "
                "LEFT JOIN assistant_billing b ON b.assistant_id = a.id "
                "WHERE a.id = ? AND EXISTS (SELECT 1 FROM active_memberships m "
                "WHERE m.workspace_id = a.workspace_id AND m.user_id = ?)", (aid, user_id)).fetchone()
        return self._row(r) if r else None

    def create_assistant(self, user_id: int, build: dict | None = None, workspace_id: int | None = None) -> dict:
        data = clean_build(build or blank_build())
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            if workspace_id is not None:
                if not ({"client_owner", "operator"} & self._workspace_roles(c, user_id, workspace_id)):
                    workspace_id = None
            else:
                workspace_id = self._writable_workspace_id(c, user_id)
            if workspace_id is None:
                c.execute("ROLLBACK")
                raise AccountError("Only a client owner or platform operator can add an assistant.")
            count = c.execute("SELECT COUNT(*) FROM assistants WHERE workspace_id = ?", (workspace_id,)).fetchone()[0]
            if count >= MAX_ASSISTANTS:
                c.execute("ROLLBACK")
                raise AccountError(f"Your shelf holds up to {MAX_ASSISTANTS} assistants. Delete one to add another.")
            aid, now = secrets.token_urlsafe(9), time.time()
            c.execute("INSERT INTO assistants "
                      "(id, user_id, workspace_id, build_json, active, created_at, updated_at) "
                      "VALUES (?, ?, ?, ?, 0, ?, ?)",
                      (aid, user_id, workspace_id, json.dumps(data), now, now))
            self._write_audit(c, workspace_id, user_id, "assistant.created", "assistant", aid,
                              {"base": data.get("base")})
            c.execute("COMMIT")
        return self.get_assistant(user_id, aid)

    def update_assistant(self, user_id: int, aid: str, build: dict | None = None, active: bool | None = None) -> dict | None:
        with self._conn() as c:
            row = c.execute(
                "SELECT a.build_json, a.workspace_id, b.status, b.amount_cents FROM assistants a "
                "LEFT JOIN assistant_billing b ON b.assistant_id = a.id "
                "WHERE a.id = ? AND EXISTS (SELECT 1 FROM active_memberships m "
                "WHERE m.workspace_id = a.workspace_id AND m.user_id = ?) "
                "AND EXISTS (SELECT 1 FROM active_memberships m WHERE m.workspace_id = a.workspace_id "
                "AND m.user_id = ? AND m.role IN ('client_owner', 'operator'))",
                (aid, user_id, user_id)).fetchone()
        if not row:
            return None
        sets, args = ["updated_at = ?"], [time.time()]
        changed_fields = []
        if build is not None:
            data = clean_build(build)
            previous = json.loads(row["build_json"])
            changed_fields = [
                key for key in ("name", "base", "personality", "skills", "knowledge", "guardrails", "integrations")
                if previous.get(key) != data.get(key)
            ]
            billed = row["amount_cents"]
            if row["status"] in ("active", "checkout_pending") and billed is not None:
                previous_amount = int(quote(Build(**previous))["total_usd"] * 100)
                next_amount = int(quote(Build(**data))["total_usd"] * 100)
                previous_shape = (previous.get("base"), len(previous.get("skills", [])),
                                  len(previous.get("knowledge", [])), tuple(sorted(previous.get("integrations", []))))
                next_shape = (data.get("base"), len(data.get("skills", [])),
                              len(data.get("knowledge", [])), tuple(sorted(data.get("integrations", []))))
                price_changed = (next_amount != billed if previous_amount == billed
                                 else next_shape != previous_shape)
                if price_changed:
                    raise AccountError("This assistant's monthly price is locked while checkout or a subscription is active.")
            sets.append("build_json = ?")
            args.append(json.dumps(data))
        if active is not None and bool(active) != bool(row["status"] == "active"):
            raise AccountError("Live status follows the Stripe subscription. Manage billing from your shelf.")
        with self._conn() as c:
            cur = c.execute(f"UPDATE assistants SET {', '.join(sets)} WHERE id = ? AND workspace_id = ?",
                            (*args, aid, row["workspace_id"]))
            if cur.rowcount:
                self._write_audit(c, row["workspace_id"], user_id, "assistant.updated", "assistant", aid,
                                  {"changed_fields": changed_fields})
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
                "SELECT a.workspace_id, b.status, b.checkout_expires_at, b.stripe_subscription_id "
                "FROM assistants a "
                "LEFT JOIN assistant_billing b ON b.assistant_id = a.id "
                "WHERE a.id = ? AND EXISTS (SELECT 1 FROM active_memberships m "
                "WHERE m.workspace_id = a.workspace_id AND m.user_id = ? "
                "AND m.role IN ('client_owner', 'operator'))", (aid, user_id)).fetchone()
            if not row:
                return False
            if row["stripe_subscription_id"] and row["status"] not in ("canceled", "incomplete_expired"):
                raise AccountError("Cancel this assistant's subscription in Manage billing before deleting it.")
            if row["status"] == "checkout_pending" and row["checkout_expires_at"] \
                    and row["checkout_expires_at"] > time.time():
                raise AccountError("Finish or wait for checkout to expire before deleting this assistant.")
            self._write_audit(c, row["workspace_id"], user_id, "assistant.deleted", "assistant", aid)
            return c.execute("DELETE FROM assistants WHERE id = ? AND workspace_id = ?",
                             (aid, row["workspace_id"])).rowcount == 1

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
            # The code was emailed to the account's address, so entering it proves they own that address.
            c.execute("UPDATE users SET email_verified_at = COALESCE(email_verified_at, ?) WHERE id = ?",
                      (now, user_id))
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
            assistant = c.execute(
                "SELECT workspace_id FROM assistants WHERE id = ? AND user_id = ?", (aid, user_id)
            ).fetchone()
            if not assistant:
                return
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
            self._write_audit(c, assistant["workspace_id"], user_id, "billing.checkout_started",
                              "assistant", aid, {"amount_cents": amount_cents})

    def apply_subscription_event(self, aid: str, user_id: int, customer_id: str | None,
                                subscription_id: str, status: str, event_created: int) -> bool:
        now = time.time()
        active = status == "active"
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            owned = c.execute("SELECT workspace_id FROM assistants WHERE id = ? AND user_id = ?",
                              (aid, user_id)).fetchone()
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
            self._write_audit(c, owned["workspace_id"], user_id, "billing.subscription_updated",
                              "assistant", aid, {"status": status})
            c.execute("COMMIT")
        return True

    def payment_state(self, user_id: int, aid: str) -> dict:
        """paid / paid_web / paid_link / can_pay_web / can_pay_link for one assistant."""
        billing = self.billing_for(user_id, aid)
        return payment_flags(billing["status"] if billing else None, billing["paid_via"] if billing else None)

    def claim_payment(self, aid: str, user_id: int, customer_id: str | None, subscription_id: str,
                      event_created: int, via: str, amount_cents: int | None = None) -> dict:
        """Mark an assistant paid. One assistant is paid for once: if it already has a different active
        subscription this changes nothing and says "duplicate", so the caller can cancel and refund the new one.

        Returns {"outcome": "activated" | "duplicate" | "stale" | "missing", "expire_checkout": session id or None}."""
        if via not in ("web", "link"):
            raise ValueError("via must be 'web' or 'link'")
        now = time.time()
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            owned = c.execute("SELECT workspace_id FROM assistants WHERE id = ? AND user_id = ?",
                              (aid, user_id)).fetchone()
            if not owned:
                c.execute("ROLLBACK")
                return {"outcome": "missing", "expire_checkout": None}
            old = c.execute("SELECT * FROM assistant_billing WHERE assistant_id = ?", (aid,)).fetchone()
            if old and old["status"] == "active" and old["stripe_subscription_id"] \
                    and old["stripe_subscription_id"] != subscription_id:
                self._write_audit(c, owned["workspace_id"], user_id, "billing.duplicate_payment_blocked",
                                  "assistant", aid, {"via": via, "already": old["paid_via"] or "web"})
                c.execute("COMMIT")
                return {"outcome": "duplicate", "expire_checkout": None}
            if old and event_created < old["event_created"]:
                c.execute("COMMIT")
                return {"outcome": "stale", "expire_checkout": None}
            pending = old["checkout_session_id"] if old and old["status"] != "active" else None
            c.execute(
                "INSERT INTO assistant_billing (assistant_id, user_id, stripe_customer_id, stripe_subscription_id, "
                "status, event_created, updated_at, paid_via, amount_cents) VALUES (?, ?, ?, ?, 'active', ?, ?, ?, ?) "
                "ON CONFLICT(assistant_id) DO UPDATE SET stripe_customer_id = COALESCE(excluded.stripe_customer_id, "
                "assistant_billing.stripe_customer_id), stripe_subscription_id = excluded.stripe_subscription_id, "
                "checkout_session_id = NULL, checkout_url = NULL, checkout_expires_at = NULL, status = 'active', "
                "event_created = excluded.event_created, updated_at = excluded.updated_at, "
                "paid_via = excluded.paid_via, amount_cents = COALESCE(excluded.amount_cents, assistant_billing.amount_cents)",
                (aid, user_id, customer_id, subscription_id, event_created, now, via, amount_cents))
            c.execute("UPDATE assistants SET active = 1, updated_at = ? WHERE id = ? AND user_id = ?", (now, aid, user_id))
            c.execute("DELETE FROM go_live_codes WHERE assistant_id = ? AND user_id = ?", (aid, user_id))
            self._write_audit(c, owned["workspace_id"], user_id, "billing.subscription_updated",
                              "assistant", aid, {"status": "active", "via": via})
            c.execute("COMMIT")
        return {"outcome": "activated", "expire_checkout": pending}

    def match_link_payment(self, email: str, base: str, reference: str | None = None) -> tuple[str, int] | str:
        """The (assistant id, user id) a payment-link purchase is for, or a plain-words reason it can't be told.

        Matches on the buyer's email to a Circuit11 AI account. A `client_reference_id` (the assistant id, when a link
        was built for one assistant) picks which assistant if the account has several."""
        email = normalize_email(email or "")
        if not email:
            return "the payment has no email address"
        with self._conn() as c:
            user = c.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
            if not user:
                return "no Circuit11 AI account uses that email"
            rows = c.execute(
                "SELECT a.id, a.build_json, (b.status = 'active') AS paid FROM assistants a "
                "LEFT JOIN assistant_billing b ON b.assistant_id = a.id WHERE a.user_id = ?",
                (user["id"],)).fetchall()
        mine = [r for r in rows if json.loads(r["build_json"] or "{}").get("base") == base]
        unpaid = [r["id"] for r in mine if not r["paid"]]
        paid = [r["id"] for r in mine if r["paid"]]
        if reference and reference in unpaid + paid:
            return reference, int(user["id"])
        if len(unpaid) == 1:
            return unpaid[0], int(user["id"])
        if len(unpaid) > 1:
            return f"that account has {len(unpaid)} unpaid '{base}' assistants and the link didn't say which"
        if len(paid) == 1:      # nothing new to pay for: claiming it will see it is already paid (a duplicate)
            return paid[0], int(user["id"])
        if paid:
            return f"that account has {len(paid)} paid '{base}' assistants and nothing unpaid to attach this to"
        return f"that account has no '{base}' assistant"

    def link_payment(self, session_id: str) -> dict | None:
        with self._conn() as c:
            row = c.execute("SELECT * FROM link_payments WHERE session_id = ?", (session_id,)).fetchone()
        return dict(row) if row else None

    def record_link_payment(self, session_id: str, slug: str, email: str | None, customer_id: str | None,
                            subscription_id: str | None, assistant_id: str | None, amount_cents: int | None,
                            outcome: str, note: str = "") -> None:
        with self._conn() as c:
            c.execute("INSERT OR REPLACE INTO link_payments (session_id, created_at, slug, email, customer_id, "
                      "subscription_id, assistant_id, amount_cents, outcome, note) VALUES (?,?,?,?,?,?,?,?,?,?)",
                      (session_id, time.time(), slug[:60], email, customer_id, subscription_id, assistant_id,
                       amount_cents, outcome, note[:500]))

    def update_subscription_status(self, subscription_id: str, status: str, event_created: int) -> bool:
        now = time.time()
        active = status == "active"
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute(
                "SELECT b.assistant_id, b.user_id, b.event_created, a.workspace_id "
                "FROM assistant_billing b JOIN assistants a ON a.id = b.assistant_id "
                "WHERE b.stripe_subscription_id = ?", (subscription_id,)).fetchone()
            if not row:
                c.execute("COMMIT")
                return False
            if event_created < row["event_created"]:
                c.execute("COMMIT")
                return True
            c.execute("UPDATE assistant_billing SET status = ?, event_created = ?, updated_at = ?, "
                      "paid_via = CASE WHEN ? THEN COALESCE(paid_via, 'web') ELSE paid_via END "
                      "WHERE stripe_subscription_id = ?", (status, event_created, now, int(active), subscription_id))
            c.execute("UPDATE assistants SET active = ?, updated_at = ? WHERE id = ? AND user_id = ?",
                      (int(active), now, row["assistant_id"], row["user_id"]))
            self._write_audit(c, row["workspace_id"], row["user_id"], "billing.subscription_updated",
                              "assistant", row["assistant_id"], {"status": status})
            c.execute("COMMIT")
        return True
