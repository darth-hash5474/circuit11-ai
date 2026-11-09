"""API tokens for programmatic access (the /api/v1 surface, the CLI and the SDK).

How they behave, in one place:

  * A token is a bearer secret like ``cmt_1a2b3c4d_<43 characters>``. Only its SHA-256 is stored, so a
    leaked database can't be used to call the API. The full value is shown once, when it is created.
  * Every token has an explicit list of scopes and a hard expiry. Nothing is implied: there are no
    wildcards, and holding one scope never grants another.
  * Only the platform operator can create tokens, and only from a session that has entered its
    authenticator code (the same unlock the operator console uses). A token can never create tokens.
  * A token never carries the operator's powers by default. A request made with an ordinary token is
    handled as a *locked* operator (see shelf/access.py): the operator sees only their own workspace,
    exactly as if they hadn't entered their authenticator code. ``operator:access`` is the explicit
    scope that lifts that, and ``billing:exempt`` is the explicit scope for skipping customer credits.
    Both are operator-level scopes, so they can only be minted while the session is unlocked, and
    they get a shorter maximum life.
  * A token stops working the moment it is revoked, expires, or its owner stops being the operator.
  * Every use, and every refusal of a token we recognise, is written to the append-only audit log.
    The secret itself is never logged.

This module owns its own table (CREATE TABLE IF NOT EXISTS) instead of a numbered migration, so it
can't collide with other schema work in flight. ``drop_schema`` is the matching rollback.
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from dataclasses import dataclass, field

from .accounts import MFA_REQUIRED_MESSAGE

TOKEN_PREFIX = "cmt_"
_TOKEN_RE = re.compile(r"^cmt_([0-9a-f]{8})_([A-Za-z0-9_-]{43})$")

ORDINARY_SCOPES = {
    "agents:read": "List and read agents, and preview a declarative apply (dry run).",
    "agents:write": "Create, change, delete and apply agents.",
    "runs:execute": "Run an agent: send it messages and get replies (uses message credits).",
}
OPERATOR_SCOPES = {
    "operator:access": "Act with the operator's all-workspaces access instead of only the operator's own workspace.",
    "billing:exempt": "Run agents without spending the workspace's message credits (operator maintenance).",
}
SCOPES = {**ORDINARY_SCOPES, **OPERATOR_SCOPES}

DEFAULT_TTL_DAYS = 30
MAX_ACTIVE_TOKENS = 50
NAME_MAX = 60

SCHEMA = """
CREATE TABLE IF NOT EXISTS api_tokens (
    id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    token_hash TEXT NOT NULL,
    scopes TEXT NOT NULL,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    revoked_at REAL,
    last_used_at REAL
);
CREATE INDEX IF NOT EXISTS api_tokens_by_user ON api_tokens(user_id, created_at);
"""


class TokenError(ValueError):
    """Something the caller can fix; the message is safe to show."""


class MfaRequired(TokenError):
    """The session hasn't entered its authenticator code."""


def max_ttl_days(scopes) -> int:
    """Operator-level tokens live shorter: they are the ones worth stealing."""
    def env(name: str, default: int) -> int:
        try:
            value = int(os.environ.get(name) or default)
        except ValueError:
            return default
        return value if value >= 1 else default
    if set(scopes) & set(OPERATOR_SCOPES):
        return env("CORTEXMODS_OPERATOR_TOKEN_MAX_DAYS", 7)
    return env("CORTEXMODS_TOKEN_MAX_DAYS", 365)


def scope_allows(granted, required: str) -> bool:
    """THE scope gate: a request may proceed only if the token was granted exactly this scope."""
    return required in granted


@dataclass(frozen=True)
class Principal:
    user_id: int
    token_id: str
    name: str
    scopes: frozenset = field(default_factory=frozenset)

    def has(self, scope: str) -> bool:
        return scope_allows(self.scopes, scope)

    @property
    def operator(self) -> bool:
        """Operator powers apply only when this exact scope was granted."""
        return self.has("operator:access")

    @property
    def payment_exempt(self) -> bool:
        """The payment exemption applies only when this exact scope was granted."""
        return self.has("billing:exempt")


@dataclass(frozen=True)
class AuthResult:
    ok: bool
    reason: str = ""                  # malformed | unknown | revoked | expired | owner_not_operator
    principal: Principal | None = None
    token_id: str | None = None       # set whenever the token was recognised, even if refused
    user_id: int | None = None


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


class TokenService:
    def __init__(self, store):
        self.store = store
        with store._conn(schema_setup=True) as c:
            c.executescript(SCHEMA)

    @staticmethod
    def drop_schema(store) -> None:
        """Rollback for this module's table. Tokens can't be recovered afterwards."""
        with store._conn(schema_setup=True) as c:
            c.execute("DROP INDEX IF EXISTS api_tokens_by_user")
            c.execute("DROP TABLE IF EXISTS api_tokens")

    # ------------------------------------------------------------------ creating
    @staticmethod
    def _mint_gate(is_operator: bool, operator_unlocked: bool) -> None:
        """Who may create a token: the operator, from a session that entered its authenticator code.

        This single check also covers the operator-level scopes (they can only be minted while unlocked)."""
        if not is_operator:
            raise TokenError("Only the platform operator can create API tokens.")
        if not operator_unlocked:
            raise MfaRequired(MFA_REQUIRED_MESSAGE)

    def mint(self, user_id: int, name: str, scopes, expires_in_days: int | None = None, *,
             operator_unlocked: bool, now: float | None = None) -> tuple[str, dict]:
        """Create a token. Returns (secret, record); the secret is never retrievable again."""
        self._mint_gate(self.store.is_operator(user_id), operator_unlocked)
        name = (name or "").strip()
        if not 1 <= len(name) <= NAME_MAX:
            raise TokenError(f"Give the token a name of 1 to {NAME_MAX} characters.")
        requested = sorted(set(scopes or []))
        if not requested:
            raise TokenError("Choose at least one scope.")
        unknown = [s for s in requested if s not in SCOPES]
        if unknown:
            raise TokenError("Unknown scope: " + ", ".join(unknown) + ". Valid scopes: " + ", ".join(SCOPES) + ".")
        days = DEFAULT_TTL_DAYS if expires_in_days is None else expires_in_days
        limit = max_ttl_days(requested)
        if isinstance(days, bool) or not isinstance(days, int) or days < 1:
            raise TokenError("The expiry must be a whole number of days, at least 1.")
        if days > limit:
            raise TokenError(f"A token with these scopes can last at most {limit} days.")
        now = time.time() if now is None else now
        with self.store._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            active = c.execute("SELECT COUNT(*) FROM api_tokens WHERE user_id = ? AND revoked_at IS NULL "
                               "AND expires_at > ?", (user_id, now)).fetchone()[0]
            if active >= MAX_ACTIVE_TOKENS:
                c.execute("ROLLBACK")
                raise TokenError(f"You already have {MAX_ACTIVE_TOKENS} active tokens. Revoke one first.")
            token_id = secrets.token_hex(4)
            secret = f"{TOKEN_PREFIX}{token_id}_{secrets.token_urlsafe(32)}"
            expires_at = now + days * 86400
            c.execute("INSERT INTO api_tokens (id, user_id, name, token_hash, scopes, created_at, expires_at) "
                      "VALUES (?, ?, ?, ?, ?, ?, ?)",
                      (token_id, user_id, name, _hash(secret), json.dumps(requested), now, expires_at))
            c.execute("COMMIT")
        self._audit(user_id, "token.created", token_id,
                    {"name": name, "scopes": requested, "expires_in_days": days})
        return secret, self._public(self._row(token_id), now)

    # ------------------------------------------------------------------ listing and revoking
    def _row(self, token_id: str):
        with self.store._conn() as c:
            return c.execute("SELECT * FROM api_tokens WHERE id = ?", (token_id,)).fetchone()

    @staticmethod
    def _public(row, now: float) -> dict:
        status = "revoked" if row["revoked_at"] else "expired" if row["expires_at"] <= now else "active"
        return {"id": row["id"], "name": row["name"], "prefix": f"{TOKEN_PREFIX}{row['id']}_…",
                "scopes": json.loads(row["scopes"]), "status": status, "created_at": row["created_at"],
                "expires_at": row["expires_at"], "last_used_at": row["last_used_at"],
                "revoked_at": row["revoked_at"]}

    def list(self, user_id: int, now: float | None = None) -> list[dict]:
        now = time.time() if now is None else now
        with self.store._conn() as c:
            rows = c.execute("SELECT * FROM api_tokens WHERE user_id = ? ORDER BY created_at DESC, id",
                             (user_id,)).fetchall()
        return [self._public(r, now) for r in rows]

    def revoke(self, user_id: int, token_id: str, now: float | None = None) -> bool:
        """Revoke one of this person's tokens. True if it is theirs (revoking twice is fine)."""
        now = time.time() if now is None else now
        with self.store._conn() as c:
            row = c.execute("SELECT revoked_at FROM api_tokens WHERE id = ? AND user_id = ?",
                            (token_id, user_id)).fetchone()
            if not row:
                return False
            changed = c.execute("UPDATE api_tokens SET revoked_at = ? WHERE id = ? AND user_id = ? "
                                "AND revoked_at IS NULL", (now, token_id, user_id)).rowcount
        if changed:
            self._audit(user_id, "token.revoked", token_id, {})
        return True

    # ------------------------------------------------------------------ using
    def authenticate(self, secret: str | None, now: float | None = None) -> AuthResult:
        """Resolve a bearer secret. Never raises; says why it refused."""
        match = _TOKEN_RE.match(secret or "")
        if not match:
            return AuthResult(False, "malformed")
        token_id = match.group(1)
        row = self._row(token_id)
        # Compare against a hash even when the id is unknown, so timing doesn't reveal which ids exist.
        stored = row["token_hash"] if row else _hash("no such token")
        if not hmac.compare_digest(stored, _hash(secret)) or not row:
            return AuthResult(False, "unknown")
        now = time.time() if now is None else now
        who = {"token_id": token_id, "user_id": row["user_id"]}
        if row["revoked_at"] is not None:
            return AuthResult(False, "revoked", **who)
        if row["expires_at"] <= now:
            return AuthResult(False, "expired", **who)
        if not self.store.is_operator(row["user_id"]):
            return AuthResult(False, "owner_not_operator", **who)
        principal = Principal(row["user_id"], token_id, row["name"], frozenset(json.loads(row["scopes"])))
        return AuthResult(True, "", principal, **who)

    def record_use(self, principal: Principal, scope: str, method: str, path: str,
                   now: float | None = None) -> None:
        now = time.time() if now is None else now
        with self.store._conn() as c:
            c.execute("UPDATE api_tokens SET last_used_at = ? WHERE id = ?", (now, principal.token_id))
        self._audit(principal.user_id, "token.used", principal.token_id,
                    {"scope": scope, "method": method, "path": path, "name": principal.name})

    def record_denied(self, user_id: int, token_id: str, reason: str, method: str, path: str,
                      required_scope: str | None = None) -> None:
        details = {"reason": reason, "method": method, "path": path}
        if required_scope:
            details["required_scope"] = required_scope
        self._audit(user_id, "token.denied", token_id, details)

    def _audit(self, user_id: int, action: str, token_id: str, details: dict) -> None:
        """One row in the person's own workspace history, like the authenticator events."""
        workspace_id = self.store.workspace_id_for_user(user_id) or 0
        self.store.log_audit(user_id, workspace_id, action, "api_token", token_id, details)


def grants_billing_exemption(store, user_id: int, token_id: str, now: float) -> bool:
    """True only if this exact token is live, belongs to a current operator, and was explicitly granted
    billing:exempt. Read fresh from the database every time; anything unexpected is False."""
    try:
        with store._conn() as c:
            row = c.execute(
                "SELECT t.scopes FROM api_tokens t WHERE t.id = ? AND t.user_id = ? AND t.revoked_at IS NULL "
                "AND t.expires_at > ? AND EXISTS (SELECT 1 FROM main.memberships m "
                "WHERE m.user_id = t.user_id AND m.role = 'operator')", (token_id, user_id, now)).fetchone()
        return bool(row) and scope_allows(json.loads(row["scopes"]), "billing:exempt")
    except Exception:
        return False
