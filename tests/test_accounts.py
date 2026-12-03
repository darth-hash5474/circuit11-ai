"""Accounts and the shelf: signup, login, sessions, password storage, CRUD, limits, ownership."""
import json
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from shelf import accounts
from shelf.accounts import MAX_ASSISTANTS, AccountError, Store, check_password, hash_password
from shelf.catalog import LOCKED_GUARDRAILS
from shelf.llm import SpendLedger
from shelf.migrations import rollback_latest
from web.main import SESSION_COOKIE, create_app

H = {"x-deskflyai": "1"}
PW = "correct horse 42"
BUILD = {"name": "Snip", "base": "scheduler", "personality": "friendly", "skills": ["book_meetings"],
         "knowledge": [{"type": "faq", "label": "Hours", "text": "9-6"}], "guardrails": list(LOCKED_GUARDRAILS),
         "integrations": ["calendar"]}


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "shelf.db")


@pytest.fixture
def app(tmp_path, store):
    return create_app(budget=SpendLedger(tmp_path / "s.db", daily_limit_usd=5), store=store)


def signup(app, email="alice@example.com", password=PW) -> TestClient:
    c = TestClient(app)
    r = c.post("/api/auth/signup", json={"email": email, "password": password}, headers=H)
    assert r.status_code == 201, r.text
    return c


# --------------------------------------------------------------------------- passwords
def test_passwords_are_scrypt_hashed_and_salted():
    a, b = hash_password(PW), hash_password(PW)
    assert a.startswith("scrypt$") and PW not in a and a != b  # random salt each time
    assert check_password(PW, a) and not check_password("wrong password!", a)
    assert not check_password(PW, "garbage")


def test_production_default_cost(monkeypatch):
    monkeypatch.delenv("DESKFLYAI_SCRYPT_N", raising=False)
    assert accounts._scrypt_n() == 2 ** 15


def test_database_never_holds_the_password(store):
    store.create_user("alice@example.com", PW)
    raw = store.path.read_bytes()
    assert PW.encode() not in raw


def test_new_accounts_do_not_expose_credit_entitlements(store):
    user_id = store.create_user("alice@example.com", PW)
    assert store.get_user(user_id) == {"id": user_id, "email": "alice@example.com"}


def test_daily_test_drive_allowance_cannot_be_exceeded_under_concurrency(store):
    user_id = store.create_user("alice@example.com", PW)
    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(
            lambda i: store.reserve_test_drive(user_id, f"request-{i}", 30), range(40)
        ))
    assert results.count("reserved") == 30
    assert results.count("limited") == 10
    assert store.test_drive_usage(user_id)["used"] == 30


def test_test_drive_failure_refunds_allowance_and_duplicate_is_rejected(store):
    user_id = store.create_user("alice@example.com", PW)
    assert store.reserve_test_drive(user_id, "one", 30) == "reserved"
    assert store.reserve_test_drive(user_id, "one", 30) == "duplicate"
    assert store.finish_test_drive(user_id, "one", success=False)
    assert store.test_drive_usage(user_id)["used"] == 0
    assert store.finish_test_drive(user_id, "one", success=True) is False


def test_test_drive_allowance_resets_on_utc_day_boundary(store):
    user_id = store.create_user("alice@example.com", PW)
    assert store.reserve_test_drive(user_id, "day-one", 1, now=0) == "reserved"
    assert store.finish_test_drive(user_id, "day-one", success=True)
    assert store.test_drive_usage(user_id, now=0)["used"] == 1
    assert store.test_drive_usage(user_id, now=86400)["used"] == 0
    assert store.reserve_test_drive(user_id, "day-two", 1, now=86400) == "reserved"


def test_active_paid_assistant_gets_larger_daily_test_allowance(store):
    user_id = store.create_user("alice@example.com", PW)
    assistant_id = store.create_assistant(user_id)["id"]
    with store._conn() as c:
        c.execute(
            "INSERT INTO assistant_billing (assistant_id, user_id, status, updated_at) VALUES (?, ?, 'active', ?)",
            (assistant_id, user_id, time.time()),
        )
    assert store.test_drive_limit(user_id) == 200


def test_usage_migration_refuses_rollback_after_data_is_collected(store):
    user_id = store.create_user("alice@example.com", PW)
    store.record_api_usage(user_id, None, "request-one", "model-a", 3, 4, 0, 0, 0.01, "test_drive")
    with store._conn() as c:
        assert rollback_latest(c) and rollback_latest(c)   # migrations 7 and 6 (variants, tickets) are empty
        with pytest.raises(RuntimeError, match="usage or waitlist"):
            rollback_latest(c)


def test_waitlist_is_deduplicated_and_unsubscribe_token_is_one_time(store):
    assert store.request_waitlist("Waiter@example.com", None, "calendar")
    assert store.request_waitlist("waiter@example.com", None, "calendar")
    pending = store.pending_waitlist("calendar")
    assert len(pending) == 1 and pending[0]["email"] == "waiter@example.com"
    token = store.issue_waitlist_unsubscribe_token(pending[0]["id"])
    assert token and token.encode() not in store.path.read_bytes()
    assert store.unsubscribe_waitlist(token)
    assert not store.unsubscribe_waitlist(token)
    assert store.pending_waitlist("calendar") == []
    store.request_waitlist("waiter@example.com", None, "calendar")
    assert len(store.pending_waitlist("calendar")) == 1


def test_usage_logs_store_provider_metadata_without_message_content(store):
    user_id = store.create_user("alice@example.com", PW)
    store.record_api_usage(user_id, "assistant-1", "request-one", "model-a", 3, 4, 1, 2, 0.01,
                           "live_chat")
    with sqlite3.connect(store.path) as c:
        columns = {row[1] for row in c.execute("PRAGMA table_info(api_usage_logs)")}
        row = c.execute(
            "SELECT user_id, assistant_id, model, input_tokens, output_tokens, cache_read_tokens, "
            "cache_creation_tokens, cost_usd, kind FROM api_usage_logs"
        ).fetchone()
    assert "message" not in columns and "content" not in columns
    assert row == (user_id, "assistant-1", "model-a", 3, 4, 1, 2, 0.01, "live_chat")


def test_account_spend_reservations_cannot_exceed_daily_limit_under_concurrency(store):
    user_id = store.create_user("alice@example.com", PW)
    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(
            lambda i: store.reserve_api_usage(user_id, f"spend-{i}", 1.0, 3.0), range(12)
        ))
    assert results.count("reserved") == 3
    assert results.count("limited") == 9
    for i, result in enumerate(results):
        if result == "reserved":
            store.release_api_usage(user_id, f"spend-{i}")


def test_workspace_spend_ceiling_is_shared_by_members(store):
    owner_id = store.create_user("spend-owner@example.com", PW)
    reviewer_id = store.create_user("spend-reviewer@example.com", PW)
    workspace_id = store.workspace_id_for_user(owner_id)
    assert store.add_member(owner_id, workspace_id, "spend-reviewer@example.com", "client_reviewer")
    assert store.reserve_api_usage(owner_id, "owner-reservation", 0.6, 1.0, workspace_id=workspace_id) == "reserved"
    assert store.reserve_api_usage(reviewer_id, "reviewer-reservation", 0.6, 1.0,
                                   workspace_id=workspace_id) == "limited"
    assert store.reserve_api_usage(reviewer_id, "outsider-reservation", 0.1, 1.0,
                                   workspace_id=workspace_id + 9999) == "limited"


def test_workspace_membership_scopes_reads_and_limits_reviewer_writes(store):
    owner_id = store.create_user("owner@example.com", PW)
    reviewer_id = store.create_user("reviewer@example.com", PW)
    outsider_id = store.create_user("outsider@example.com", PW)
    assistant_id = store.create_assistant(owner_id, BUILD)["id"]
    workspace_id = store.workspace_id_for_user(owner_id)

    assert store.add_member(owner_id, workspace_id, "reviewer@example.com", "client_reviewer")
    assert store.get_assistant(reviewer_id, assistant_id)["id"] == assistant_id
    assert store.get_assistant(outsider_id, assistant_id) is None
    assert assistant_id in [item["id"] for item in store.list_assistants(reviewer_id)]
    assert store.workspace_id_for_assistant(reviewer_id, assistant_id) == workspace_id
    assert store.update_assistant(reviewer_id, assistant_id, build=BUILD) is None
    reviewer_assistant_id = store.create_assistant(reviewer_id, BUILD)["id"]
    assert store.workspace_id_for_assistant(reviewer_id, reviewer_assistant_id) != workspace_id
    assert store.list_members(reviewer_id, workspace_id)
    assert store.list_members(outsider_id, workspace_id) is None


def test_configured_operator_gets_audited_membership_across_workspaces(tmp_path, monkeypatch):
    monkeypatch.setenv("DESKFLYAI_OPERATOR_EMAIL", "operator@example.com")
    store = Store(tmp_path / "operator.db")
    owner_id = store.create_user("client@example.com", PW)
    operator_id = store.create_user("operator@example.com", PW)
    owner_workspace = store.workspace_id_for_user(owner_id)

    operator_workspaces = {item["id"]: item for item in store.list_workspaces(operator_id)}
    assert owner_workspace in operator_workspaces
    assert "operator" in operator_workspaces[owner_workspace]["roles"]
    with store._conn() as c:
        action = c.execute(
            "SELECT action FROM audit_log WHERE workspace_id = ? AND actor_user_id = ?",
            (owner_workspace, operator_id),
        ).fetchone()
    assert action["action"] == "membership.added"


def test_workspace_credit_reservations_are_atomic_and_idempotent(store):
    user_id = store.create_user("credits@example.com", PW)
    workspace_id = store.workspace_id_for_user(user_id)
    with store._conn() as c:
        c.execute(
            "UPDATE workspaces SET managed_by_operator = 1, message_credits_remaining = 3 WHERE id = ?",
            (workspace_id,),
        )

    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(
            lambda i: store.reserve_workspace_credit(
                user_id, workspace_id, f"credit-{i}", "assistant", "chat"
            ),
            range(12),
        ))
    assert results.count("reserved") == 3
    assert results.count("limited") == 9
    winner = f"credit-{results.index('reserved')}"   # threads race, so any 3 of the 12 may win
    assert store.reserve_workspace_credit(user_id, workspace_id, winner, "assistant") == "duplicate"
    with store._conn() as c:
        assert c.execute(
            "SELECT message_credits_remaining FROM workspaces WHERE id = ?", (workspace_id,)
        ).fetchone()[0] == 0
        assert c.execute(
            "SELECT COUNT(*) FROM credit_ledger WHERE workspace_id = ? AND reason = 'execution'",
            (workspace_id,),
        ).fetchone()[0] == 3
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            c.execute("UPDATE credit_ledger SET delta = 0")


def test_workspace_execution_failure_refunds_once(store):
    user_id = store.create_user("refund@example.com", PW)
    workspace_id = store.workspace_id_for_user(user_id)
    with store._conn() as c:
        c.execute(
            "UPDATE workspaces SET managed_by_operator = 1, message_credits_remaining = 1 WHERE id = ?",
            (workspace_id,),
        )
    assert store.reserve_workspace_credit(user_id, workspace_id, "failed-run", "assistant") == "reserved"
    assert store.finish_workspace_execution(user_id, "failed-run", success=False)
    assert not store.finish_workspace_execution(user_id, "failed-run", success=False)
    with store._conn() as c:
        assert c.execute(
            "SELECT message_credits_remaining FROM workspaces WHERE id = ?", (workspace_id,)
        ).fetchone()[0] == 1
        assert c.execute(
            "SELECT delta FROM credit_ledger WHERE request_id = 'failed-run' ORDER BY delta"
        ).fetchall()[0][0] == -1


def test_audit_log_omits_agent_content_and_rejects_edits(store):
    user_id = store.create_user("audit@example.com", PW)
    sensitive_text = "private customer file text"
    build = {**BUILD, "knowledge": [{"type": "faq", "label": "Private", "text": sensitive_text}]}
    store.create_assistant(user_id, build)
    with store._conn() as c:
        row = c.execute("SELECT details_json FROM audit_log WHERE action = 'assistant.created'").fetchone()
        assert sensitive_text not in row["details_json"]
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            c.execute("UPDATE audit_log SET action = 'changed'")
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            c.execute("DELETE FROM audit_log")


def test_account_deletion_removes_workspace_and_keeps_non_identifying_audit_record(store):
    user_id = store.create_user("delete-me@example.com", PW)
    workspace_id = store.workspace_id_for_user(user_id)
    assert store.delete_user(user_id)
    with store._conn() as c:
        assert c.execute("SELECT COUNT(*) FROM workspaces WHERE id = ?", (workspace_id,)).fetchone()[0] == 0
        row = c.execute(
            "SELECT actor_user_id, workspace_id FROM audit_log WHERE action = 'workspace.created'"
        ).fetchone()
    assert row[:] == (user_id, workspace_id)
    assert store.create_user("new-account@example.com", PW) > user_id


def test_latest_migrations_roll_back_in_order_on_an_empty_database(store):
    with store._conn() as c:
        for _ in range(7):
            assert rollback_latest(c)
        assert c.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] == 0


def test_foundation_schema_includes_conversation_and_eval_models(store):
    with store._conn() as c:
        tables = {row["name"] for row in c.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )}
        assert {"workspaces", "memberships", "audit_log", "conversations", "messages",
                "escalations", "risk_rules", "corrections", "eval_cases", "eval_runs",
                "eval_run_cases", "credit_ledger", "api_usage_logs", "stripe_events",
                "trial_sessions"} <= tables
        message_columns = {row["name"]: row["type"] for row in c.execute("PRAGMA table_info(messages)")}
    assert message_columns["content"] == "BLOB"


def test_workspace_migration_preserves_existing_users_and_assistants(tmp_path):
    path = tmp_path / "legacy.db"
    with sqlite3.connect(path) as c:
        c.executescript(accounts.SCHEMA)
        user_id = c.execute(
            "INSERT INTO users (email, password_hash, created_at) VALUES (?, ?, ?)",
            ("legacy@example.com", "already-hashed", time.time()),
        ).lastrowid
        assistant_id = "legacy-assistant"
        c.execute(
            "INSERT INTO assistants (id, user_id, build_json, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
            (assistant_id, user_id, json.dumps(BUILD), time.time(), time.time()),
        )

    migrated = Store(path)
    assistant = migrated.get_assistant(user_id, assistant_id)
    assert assistant["build"]["name"] == BUILD["name"]
    workspace_id = migrated.workspace_id_for_user(user_id)
    assert workspace_id is not None
    with migrated._conn() as c:
        assert c.execute(
            "SELECT workspace_id FROM assistants WHERE id = ?", (assistant_id,)
        ).fetchone()[0] == workspace_id


# --------------------------------------------------------------------------- signup rules
@pytest.mark.parametrize("email,password,needle", [
    ("not-an-email", PW, "valid email"),
    ("alice@example", PW, "valid email"),
    ("alice@example.com", "short", "at least 10"),
    ("alice@example.com", "aaaaaaaaaaaa", "harder-to-guess"),
    ("alice@example.com", "alice@example.com", "harder-to-guess"),
])
def test_signup_rules(store, email, password, needle):
    with pytest.raises(AccountError, match=needle):
        store.create_user(email, password)


def test_duplicate_email_is_case_insensitive(store):
    store.create_user("Alice@Example.com", PW)
    with pytest.raises(AccountError, match="already exists"):
        store.create_user("alice@example.com ", PW)


def test_signup_endpoint_sets_safe_session_cookie(app):
    c = TestClient(app)
    r = c.post("/api/auth/signup", json={"email": "alice@example.com", "password": PW}, headers=H)
    assert r.status_code == 201 and r.json()["user"]["email"] == "alice@example.com"
    cookie = r.headers["set-cookie"]
    assert f"{SESSION_COOKIE}=" in cookie and "HttpOnly" in cookie and "samesite=lax" in cookie.lower()
    assert c.get("/api/me").json()["user"]["email"] == "alice@example.com"


def test_workspace_member_api_enforces_role_and_tenant_scope(app):
    owner = signup(app, "owner@example.com")
    reviewer = signup(app, "reviewer@example.com")
    outsider = signup(app, "outsider@example.com")
    assistant_response = owner.post("/api/assistants", json={"build": BUILD}, headers=H)
    assert assistant_response.status_code == 201
    assistant_id = assistant_response.json()["id"]
    workspace_id = owner.get("/api/workspaces").json()["workspaces"][0]["id"]

    added = owner.post(
        f"/api/workspaces/{workspace_id}/members",
        json={"email": "reviewer@example.com", "role": "client_reviewer"},
        headers=H,
    )
    assert added.status_code == 201
    assert reviewer.get(f"/api/assistants/{assistant_id}").status_code == 200
    assert reviewer.put(f"/api/assistants/{assistant_id}", json={"build": BUILD}, headers=H).status_code == 404
    assert reviewer.delete(f"/api/assistants/{assistant_id}/messages", headers=H).status_code == 404
    assert reviewer.delete(f"/api/assistants/{assistant_id}/questions", headers=H).status_code == 404
    assert outsider.get(f"/api/assistants/{assistant_id}").status_code == 404
    assert outsider.get(f"/api/workspaces/{workspace_id}/members").status_code == 404


def test_https_public_origin_always_sets_secure_cookie(tmp_path, monkeypatch):
    monkeypatch.setenv("DESKFLYAI_PUBLIC_URL", "https://deskflyai.example")
    monkeypatch.setenv("DESKFLYAI_SECURE_COOKIES", "0")
    c = TestClient(create_app(
        budget=SpendLedger(tmp_path / "s.db", daily_limit_usd=5),
        store=Store(tmp_path / "shelf.db"),
    ), base_url="https://testserver")
    r = c.post("/api/auth/signup", json={"email": "secure@example.com", "password": PW}, headers=H)
    assert r.status_code == 201 and "secure" in r.headers["set-cookie"].lower()


def test_signup_errors_are_readable(app):
    c = TestClient(app)
    r = c.post("/api/auth/signup", json={"email": "nope", "password": PW}, headers=H)
    assert r.status_code == 400 and "valid email" in r.json()["detail"]


# --------------------------------------------------------------------------- login / sessions
def test_login_and_generic_failures(app):
    signup(app)
    c = TestClient(app)
    bad_pw = c.post("/api/auth/login", json={"email": "alice@example.com", "password": "wrong password!"}, headers=H)
    no_user = c.post("/api/auth/login", json={"email": "nobody@example.com", "password": PW}, headers=H)
    assert bad_pw.status_code == no_user.status_code == 401
    assert bad_pw.json()["detail"] == no_user.json()["detail"]  # doesn't reveal which emails exist
    ok = c.post("/api/auth/login", json={"email": "ALICE@example.com", "password": PW}, headers=H)
    assert ok.status_code == 200 and c.get("/api/me").status_code == 200


def test_login_is_rate_limited(app):
    signup(app)
    c = TestClient(app)
    for _ in range(10):
        c.post("/api/auth/login", json={"email": "alice@example.com", "password": "wrong password!"}, headers=H)
    r = c.post("/api/auth/login", json={"email": "alice@example.com", "password": PW}, headers=H)
    assert r.status_code == 429


def test_logout_ends_the_session(app):
    c = signup(app)
    assert c.post("/api/auth/logout", headers=H).status_code == 200
    assert c.get("/api/me").status_code == 401


def test_expired_and_forged_sessions_fail(store):
    uid = store.create_user("alice@example.com", PW)
    token = store.create_session(uid)
    assert store.user_for(token)["id"] == uid
    assert store.user_for("forged-token") is None and store.user_for(None) is None
    with sqlite3.connect(store.path) as c:
        c.execute("UPDATE sessions SET expires_at = ?", (time.time() - 1,))
    assert store.user_for(token) is None


def test_session_tokens_are_stored_hashed(store):
    uid = store.create_user("alice@example.com", PW)
    token = store.create_session(uid)
    assert token.encode() not in store.path.read_bytes()


# --------------------------------------------------------------------------- the shelf
def test_shelf_crud(app):
    c = signup(app)
    assert c.get("/api/assistants").json() == {"assistants": []}
    blank = c.post("/api/assistants", json={}, headers=H)
    assert blank.status_code == 201 and blank.json()["build"]["guardrails"] == list(LOCKED_GUARDRAILS)
    aid = c.post("/api/assistants", json={"build": BUILD}, headers=H).json()["id"]
    got = c.get(f"/api/assistants/{aid}").json()
    assert got["build"]["name"] == "Snip" and got["active"] is False
    upd = c.put(f"/api/assistants/{aid}", json={"build": {**BUILD, "name": "Snippy"}, "active": False}, headers=H).json()
    assert upd["build"]["name"] == "Snippy" and upd["active"] is False
    dup = c.post(f"/api/assistants/{aid}/duplicate", headers=H).json()
    assert dup["id"] != aid and dup["build"]["name"] == "Snippy (copy)"
    assert len(c.get("/api/assistants").json()["assistants"]) == 3
    assert c.delete(f"/api/assistants/{aid}", headers=H).status_code == 200
    assert c.get(f"/api/assistants/{aid}").status_code == 404


def test_locked_rules_are_always_kept(app):
    c = signup(app)
    r = c.post("/api/assistants", json={"build": {**BUILD, "guardrails": ["on_topic"]}}, headers=H).json()
    assert r["build"]["guardrails"][:2] == list(LOCKED_GUARDRAILS)


def test_invalid_builds_are_rejected(app):
    c = signup(app)
    r = c.post("/api/assistants", json={"build": {**BUILD, "base": "robot"}}, headers=H)
    assert r.status_code == 400 and "isn't valid" in r.json()["detail"]
    aid = c.post("/api/assistants", json={"build": BUILD}, headers=H).json()["id"]
    assert c.put(f"/api/assistants/{aid}", json={"build": {**BUILD, "skills": ["teleport"]}}, headers=H).status_code == 400


def test_shelf_limit(app, monkeypatch):
    monkeypatch.setattr(accounts, "MAX_ASSISTANTS", 2)
    c = signup(app)
    for _ in range(2):
        assert c.post("/api/assistants", json={}, headers=H).status_code == 201
    r = c.post("/api/assistants", json={}, headers=H)
    assert r.status_code == 400 and "up to 2" in r.json()["detail"]
    assert MAX_ASSISTANTS == 25  # the real default


def test_users_cannot_touch_each_others_assistants(app):
    alice, bob = signup(app, "alice@example.com"), signup(app, "bob@example.com")
    aid = alice.post("/api/assistants", json={"build": BUILD}, headers=H).json()["id"]
    assert bob.get("/api/assistants").json() == {"assistants": []}
    assert bob.get(f"/api/assistants/{aid}").status_code == 404
    assert bob.put(f"/api/assistants/{aid}", json={"active": False}, headers=H).status_code == 404
    assert bob.post(f"/api/assistants/{aid}/duplicate", headers=H).status_code == 404
    assert bob.delete(f"/api/assistants/{aid}", headers=H).status_code == 404
    assert alice.get(f"/api/assistants/{aid}").json()["active"] is False  # untouched


def test_shelf_needs_login_and_header(app):
    anon = TestClient(app)
    assert anon.get("/api/assistants").status_code == 401
    assert anon.post("/api/assistants", json={}, headers=H).status_code == 401
    c = signup(app)
    assert c.post("/api/assistants", json={}).status_code == 403          # missing header
    aid = c.post("/api/assistants", json={}, headers=H).json()["id"]
    assert c.delete(f"/api/assistants/{aid}").status_code == 403
    assert c.put(f"/api/assistants/{aid}", json={}).status_code == 403


def test_old_database_gets_new_columns(tmp_path):
    """A database made before amount_cents existed still works after an upgrade."""
    import sqlite3
    from shelf.accounts import SCHEMA
    path = tmp_path / "old.db"
    old_schema = SCHEMA.replace("    amount_cents INTEGER,\n", "")
    assert old_schema != SCHEMA
    with sqlite3.connect(path) as c:
        c.executescript(old_schema)
    store = Store(path)
    uid = store.create_user("old@example.com", "correct horse 42")
    item = store.create_assistant(uid, {})
    assert store.list_assistants(uid)[0]["id"] == item["id"]
    Store(path)  # running the upgrade twice is harmless


# ------------------------------------------------------------------ password reset
def reset_app(tmp_path):
    sent = []
    store = Store(tmp_path / "shelf.db")
    app = create_app(llm_factory=lambda: None, budget=SpendLedger(tmp_path / "s.db", daily_limit_usd=5), store=store,
                     mailer=lambda to, subject, text: sent.append((to, subject, text)))
    c = TestClient(app)
    assert c.post("/api/auth/signup", json={"email": "owner@example.com", "password": PW}, headers=H).status_code == 201
    return app, c, sent


def link_token(text):
    import re
    return re.search(r"#/reset/([A-Za-z0-9_-]+)", text).group(1)


def test_password_reset_flow(tmp_path):
    app, old_session, sent = reset_app(tmp_path)
    anon = TestClient(app)
    r = anon.post("/api/auth/forgot", json={"email": "Owner@Example.com"}, headers=H)
    assert r.status_code == 200 and len(sent) == 1 and sent[0][0] == "owner@example.com"
    token = link_token(sent[0][2])
    assert anon.post("/api/auth/reset", json={"token": token, "password": "short"}, headers=H).status_code == 400
    r = anon.post("/api/auth/reset", json={"token": token, "password": "a brand new phrase 7"}, headers=H)
    assert r.status_code == 200 and anon.get("/api/me").status_code == 200
    assert old_session.get("/api/me").status_code == 401                       # old logins are ended
    assert anon.post("/api/auth/reset", json={"token": token, "password": "another new phrase 8"},
                     headers=H).status_code == 400                               # the link works once
    assert TestClient(app).post("/api/auth/login", json={"email": "owner@example.com", "password": PW},
                                headers=H).status_code == 401
    assert TestClient(app).post("/api/auth/login", json={"email": "owner@example.com", "password": "a brand new phrase 7"},
                                headers=H).status_code == 200


def test_forgot_password_does_not_reveal_accounts(tmp_path):
    app, _, sent = reset_app(tmp_path)
    anon = TestClient(app)
    real = anon.post("/api/auth/forgot", json={"email": "owner@example.com"}, headers=H).json()
    fake = anon.post("/api/auth/forgot", json={"email": "nobody@example.com"}, headers=H).json()
    assert real == fake and len(sent) == 1


def test_reset_links_expire(tmp_path, monkeypatch):
    app, _, sent = reset_app(tmp_path)
    anon = TestClient(app)
    anon.post("/api/auth/forgot", json={"email": "owner@example.com"}, headers=H)
    token = link_token(sent[0][2])
    real_time = time.time
    monkeypatch.setattr(accounts.time, "time", lambda: real_time() + accounts.RESET_TTL_S + 5)
    assert anon.post("/api/auth/reset", json={"token": token, "password": "a brand new phrase 7"}, headers=H).status_code == 400


def test_only_the_token_hash_is_stored(tmp_path):
    app, _, sent = reset_app(tmp_path)
    TestClient(app).post("/api/auth/forgot", json={"email": "owner@example.com"}, headers=H)
    token = link_token(sent[0][2])
    raw = (tmp_path / "shelf.db").read_bytes()
    assert token.encode() not in raw


# ------------------------------------------------------------------ deleting an account
def test_delete_account_removes_everything_and_cancels_billing(tmp_path, monkeypatch):
    from types import SimpleNamespace
    canceled, expired = [], []
    fake_stripe = SimpleNamespace(v1=SimpleNamespace(
        subscriptions=SimpleNamespace(cancel=lambda sid: canceled.append(sid)),
        checkout=SimpleNamespace(sessions=SimpleNamespace(expire=lambda sid: expired.append(sid)))))
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_fake")
    store = Store(tmp_path / "shelf.db")
    app = create_app(llm_factory=lambda: None, budget=SpendLedger(tmp_path / "s.db", daily_limit_usd=5), store=store,
                     stripe_client_factory=lambda key: fake_stripe)
    owner, other = TestClient(app), TestClient(app)
    owner.post("/api/auth/signup", json={"email": "owner@example.com", "password": PW}, headers=H)
    other.post("/api/auth/signup", json={"email": "other@example.com", "password": PW}, headers=H)
    paid = owner.post("/api/assistants", json={}, headers=H).json()["id"]
    pending = owner.post("/api/assistants", json={}, headers=H).json()["id"]
    kept = other.post("/api/assistants", json={}, headers=H).json()["id"]
    uid = owner.get("/api/me").json()["user"]["id"]
    with store._conn() as c:
        c.execute("INSERT INTO assistant_billing (assistant_id, user_id, stripe_subscription_id, status, updated_at) "
                  "VALUES (?, ?, 'sub_123', 'active', 0)", (paid, uid))
        c.execute("INSERT INTO assistant_billing (assistant_id, user_id, checkout_session_id, status, updated_at) "
                  "VALUES (?, ?, 'cs_456', 'checkout_pending', 0)", (pending, uid))

    r = owner.request("DELETE", "/api/account", json={"password": "wrong password here"}, headers=H)
    assert r.status_code == 400 and owner.get("/api/me").status_code == 200 and canceled == []

    r = owner.request("DELETE", "/api/account", json={"password": PW}, headers=H)
    assert r.status_code == 200
    assert canceled == ["sub_123"] and expired == ["cs_456"]
    assert owner.get("/api/me").status_code == 401
    assert TestClient(app).post("/api/auth/login", json={"email": "owner@example.com", "password": PW},
                                headers=H).status_code == 401
    with store._conn() as c:
        assert c.execute("SELECT COUNT(*) FROM assistants WHERE user_id = ?", (uid,)).fetchone()[0] == 0
        assert c.execute("SELECT COUNT(*) FROM assistant_billing WHERE user_id = ?", (uid,)).fetchone()[0] == 0
    assert other.get(f"/api/assistants/{kept}").status_code == 200          # other people's data is untouched


def test_delete_account_keeps_everything_if_stripe_fails(tmp_path, monkeypatch):
    import stripe
    from types import SimpleNamespace
    def boom(sid):
        raise stripe.APIConnectionError("down")
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_fake")
    store = Store(tmp_path / "shelf.db")
    app = create_app(llm_factory=lambda: None, budget=SpendLedger(tmp_path / "s.db", daily_limit_usd=5), store=store,
                     stripe_client_factory=lambda key: SimpleNamespace(v1=SimpleNamespace(
                         subscriptions=SimpleNamespace(cancel=boom))))
    owner = TestClient(app)
    owner.post("/api/auth/signup", json={"email": "owner@example.com", "password": PW}, headers=H)
    aid = owner.post("/api/assistants", json={}, headers=H).json()["id"]
    uid = owner.get("/api/me").json()["user"]["id"]
    with store._conn() as c:
        c.execute("INSERT INTO assistant_billing (assistant_id, user_id, stripe_subscription_id, status, updated_at) "
                  "VALUES (?, ?, 'sub_1', 'active', 0)", (aid, uid))
    assert owner.request("DELETE", "/api/account", json={"password": PW}, headers=H).status_code == 502
    assert owner.get(f"/api/assistants/{aid}").status_code == 200
