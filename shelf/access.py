"""Keeps a locked operator out of client data everywhere, not just on the operator routes.

The platform operator holds an `operator` membership row in every workspace. Left alone, any query
that asks "is this user a member of that workspace?" would treat the operator as one, even before
they have entered their authenticator code.

So every database connection gets an `active_memberships` view: the memberships table, minus the
operator rows of whoever is currently locked. Queries that decide who may see or change something
read that view instead of the raw table. The lock is a per-request value, set in one place
(Store.user_for, the only way a session cookie becomes a user), so a route can't forget to apply it.
"""
from contextvars import ContextVar

# The user id of an operator who has not unlocked this request's session, else None.
LOCKED_OPERATOR: ContextVar[int | None] = ContextVar("locked_operator", default=None)


# The verified session behind this request as (user_id, sha256 of its cookie token), else None. Set in the
# same single place as the lock (Store.user_for). It only says WHICH session to look up: whether that session
# is currently unlocked is always re-read from the database (Store.billing_exempt), never trusted from here.
SESSION: ContextVar[tuple[int, str] | None] = ContextVar("session", default=None)


# The API token behind this request as (user_id, token_id), else None. Set only by the bearer-token door
# (web/api_v1.py), never by a cookie session. Like SESSION it only says WHICH token to look up: whether it
# may skip customer credits is always re-read from the database (Store.billing_exempt).
API_TOKEN: ContextVar[tuple[int, str] | None] = ContextVar("api_token", default=None)


def set_api_token(user_id: int | None, token_id: str | None = None) -> None:
    API_TOKEN.set((user_id, token_id) if user_id is not None and token_id else None)


def set_locked_operator(user_id: int | None) -> None:
    LOCKED_OPERATOR.set(user_id)


def set_session(user_id: int | None, token_hash: str | None = None) -> None:
    SESSION.set((user_id, token_hash) if user_id is not None and token_hash else None)


def install(conn) -> None:
    """Add the per-connection function and the temporary `active_memberships` view."""
    conn.create_function("cm_operator_locked", 1,
                         lambda user_id: 1 if user_id is not None and user_id == LOCKED_OPERATOR.get() else 0)
    conn.execute("CREATE TEMP VIEW IF NOT EXISTS active_memberships AS "
                 "SELECT * FROM main.memberships WHERE NOT (role = 'operator' AND cm_operator_locked(user_id))")
