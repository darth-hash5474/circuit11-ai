"""Versioned, reversible SQLite schema migrations."""
import sqlite3
import time


MIGRATION_VERSION = 5

UPGRADE_1 = (
    "ALTER TABLE users ADD COLUMN subscription_tier TEXT NOT NULL DEFAULT 'free' "
    "CHECK (subscription_tier IN ('free', 'web_chat', 'text_messages'))",
    "ALTER TABLE users ADD COLUMN message_credits_remaining INTEGER NOT NULL DEFAULT 0 "
    "CHECK (message_credits_remaining >= 0)",
    "ALTER TABLE users ADD COLUMN credits_reset_at REAL",
    "ALTER TABLE assistants ADD COLUMN is_public INTEGER NOT NULL DEFAULT 0 CHECK (is_public IN (0, 1))",
    "ALTER TABLE assistants ADD COLUMN public_slug TEXT",
    "ALTER TABLE assistants ADD COLUMN public_snapshot TEXT",
    "ALTER TABLE assistants ADD COLUMN public_reviewed_at REAL",
    "ALTER TABLE assistants ADD COLUMN public_noindex INTEGER NOT NULL DEFAULT 1 CHECK (public_noindex IN (0, 1))",
    "CREATE UNIQUE INDEX assistants_public_slug ON assistants(public_slug) WHERE public_slug IS NOT NULL",
    """CREATE TABLE credit_ledger (
        id INTEGER PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        delta INTEGER NOT NULL,
        reason TEXT NOT NULL CHECK (reason IN ('execution', 'plan_grant', 'refund', 'manual')),
        request_id TEXT NOT NULL,
        created_at REAL NOT NULL,
        UNIQUE (user_id, request_id, reason)
    )""",
    """CREATE TABLE execution_reservations (
        id INTEGER PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        agent_id TEXT,
        request_id TEXT NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('chat', 'classify', 'embed', 'tool')),
        status TEXT NOT NULL CHECK (status IN ('reserved', 'settled', 'refunded')),
        created_at REAL NOT NULL,
        completed_at REAL,
        UNIQUE (user_id, request_id)
    )""",
    """CREATE TABLE api_usage_logs (
        id INTEGER PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        agent_id TEXT,
        request_id TEXT NOT NULL,
        model TEXT NOT NULL,
        input_tokens INTEGER NOT NULL DEFAULT 0 CHECK (input_tokens >= 0),
        output_tokens INTEGER NOT NULL DEFAULT 0 CHECK (output_tokens >= 0),
        cost_usd REAL NOT NULL DEFAULT 0 CHECK (cost_usd >= 0),
        kind TEXT NOT NULL CHECK (kind IN ('chat', 'classify', 'embed', 'tool')),
        status TEXT NOT NULL CHECK (status IN ('success', 'failed')),
        created_at REAL NOT NULL,
        UNIQUE (user_id, request_id)
    )""",
    "CREATE INDEX api_usage_logs_by_user_created ON api_usage_logs(user_id, created_at)",
    """CREATE TABLE trial_sessions (
        id TEXT PRIMARY KEY,
        session_token_hash TEXT NOT NULL UNIQUE,
        ip_hash TEXT NOT NULL,
        agent_config_hash TEXT NOT NULL,
        messages_used INTEGER NOT NULL DEFAULT 0 CHECK (messages_used >= 0),
        created_at REAL NOT NULL,
        expires_at REAL NOT NULL
    )""",
    """CREATE TABLE waitlist_requests (
        id INTEGER PRIMARY KEY,
        email TEXT NOT NULL,
        user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
        integration TEXT NOT NULL CHECK (integration IN ('sms', 'calendar', 'payments', 'other')),
        created_at REAL NOT NULL,
        UNIQUE (email, integration)
    )""",
    """CREATE TABLE stripe_events (
        event_id TEXT PRIMARY KEY,
        type TEXT NOT NULL,
        processed_at REAL NOT NULL
    )""",
    "CREATE TRIGGER credit_ledger_no_update BEFORE UPDATE ON credit_ledger "
    "BEGIN SELECT RAISE(ABORT, 'credit_ledger is append-only'); END",
)

DOWNGRADE_1 = (
    "DROP TRIGGER credit_ledger_no_update",
    "DROP TABLE stripe_events",
    "DROP TABLE waitlist_requests",
    "DROP TABLE trial_sessions",
    "DROP INDEX api_usage_logs_by_user_created",
    "DROP TABLE api_usage_logs",
    "DROP TABLE execution_reservations",
    "DROP TABLE credit_ledger",
    "DROP INDEX assistants_public_slug",
    "ALTER TABLE assistants DROP COLUMN public_noindex",
    "ALTER TABLE assistants DROP COLUMN public_reviewed_at",
    "ALTER TABLE assistants DROP COLUMN public_snapshot",
    "ALTER TABLE assistants DROP COLUMN public_slug",
    "ALTER TABLE assistants DROP COLUMN is_public",
    "ALTER TABLE users DROP COLUMN credits_reset_at",
    "ALTER TABLE users DROP COLUMN message_credits_remaining",
    "ALTER TABLE users DROP COLUMN subscription_tier",
)

def upgrade_2(c: sqlite3.Connection) -> None:
    columns = {row[1] for row in c.execute("PRAGMA table_info(api_usage_logs)")}
    if "agent_id" in columns:
        c.execute("DROP INDEX IF EXISTS api_usage_logs_by_user_created")
        c.execute("ALTER TABLE api_usage_logs RENAME TO api_usage_logs_v1_archive")
        c.execute(
            """CREATE TABLE api_usage_logs (
                id INTEGER PRIMARY KEY,
                user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
                assistant_id TEXT,
                request_id TEXT NOT NULL UNIQUE,
                model TEXT NOT NULL,
                input_tokens INTEGER NOT NULL DEFAULT 0 CHECK (input_tokens >= 0),
                output_tokens INTEGER NOT NULL DEFAULT 0 CHECK (output_tokens >= 0),
                cache_read_tokens INTEGER NOT NULL DEFAULT 0 CHECK (cache_read_tokens >= 0),
                cache_creation_tokens INTEGER NOT NULL DEFAULT 0 CHECK (cache_creation_tokens >= 0),
                cost_usd REAL NOT NULL DEFAULT 0 CHECK (cost_usd >= 0),
                kind TEXT NOT NULL CHECK (kind IN ('live_chat', 'test_drive', 'setup_helper', 'demo_site')),
                status TEXT NOT NULL CHECK (status IN ('success', 'failed')),
                created_at REAL NOT NULL
            )"""
        )
        c.execute(
            """INSERT OR IGNORE INTO api_usage_logs
                (user_id, assistant_id, request_id, model, input_tokens, output_tokens, cost_usd, kind, status, created_at)
                SELECT user_id, agent_id, request_id, model, input_tokens, output_tokens, cost_usd,
                    CASE
                        WHEN request_id LIKE 'demo:%' THEN 'test_drive'
                        WHEN request_id LIKE 'tech:%' THEN 'setup_helper'
                        ELSE 'live_chat'
                    END,
                    status, created_at
                FROM api_usage_logs_v1_archive"""
        )
        c.execute("CREATE INDEX api_usage_logs_by_user_created ON api_usage_logs(user_id, created_at)")
        c.execute("CREATE INDEX api_usage_logs_by_assistant_created ON api_usage_logs(assistant_id, created_at)")

    waitlist_columns = {row[1] for row in c.execute("PRAGMA table_info(waitlist_requests)")}
    for name, kind in (("notified_at", "REAL"), ("unsubscribed_at", "REAL"),
                       ("unsubscribe_token_hash", "TEXT")):
        if name not in waitlist_columns:
            c.execute(f"ALTER TABLE waitlist_requests ADD COLUMN {name} {kind}")

    c.execute(
        """CREATE TABLE IF NOT EXISTS api_usage_reservations (
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            request_id TEXT NOT NULL UNIQUE,
            day TEXT NOT NULL,
            reserved_usd REAL NOT NULL CHECK (reserved_usd > 0),
            created_at REAL NOT NULL,
            PRIMARY KEY (user_id, request_id)
        )"""
    )
    c.execute("CREATE INDEX IF NOT EXISTS api_usage_reservations_by_user_day "
              "ON api_usage_reservations(user_id, day)")
    c.execute(
        """CREATE TABLE IF NOT EXISTS test_drive_reservations (
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            request_id TEXT NOT NULL,
            day TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('reserved', 'completed', 'refunded')),
            created_at REAL NOT NULL,
            PRIMARY KEY (user_id, request_id)
        )"""
    )
    c.execute("CREATE INDEX IF NOT EXISTS test_drive_reservations_by_user_day "
              "ON test_drive_reservations(user_id, day, status)")
    c.execute(
        """INSERT OR IGNORE INTO waitlist_requests (email, user_id, integration, created_at)
            SELECT u.email, w.user_id,
                CASE WHEN w.integration_id IN ('sms', 'calendar', 'payments')
                     THEN w.integration_id ELSE 'other' END,
                w.created_at
            FROM beta_waitlist w JOIN users u ON u.id = w.user_id"""
    )


def upgrade_3(c: sqlite3.Connection) -> None:
    c.execute(
        """CREATE TABLE IF NOT EXISTS workspaces (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            subscription_tier TEXT NOT NULL DEFAULT 'free',
            message_credits_remaining INTEGER NOT NULL DEFAULT 0
                CHECK (message_credits_remaining >= 0),
            credits_reset_at REAL,
            managed_by_operator INTEGER NOT NULL DEFAULT 0
                CHECK (managed_by_operator IN (0, 1)),
            retention_days INTEGER NOT NULL DEFAULT 30 CHECK (retention_days > 0),
            business_hours TEXT NOT NULL DEFAULT '{}',
            created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
            created_at REAL NOT NULL
        )"""
    )
    c.execute(
        """CREATE TABLE IF NOT EXISTS memberships (
            workspace_id INTEGER NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            role TEXT NOT NULL CHECK (role IN ('operator', 'client_owner', 'client_reviewer')),
            created_at REAL NOT NULL,
            PRIMARY KEY (workspace_id, user_id, role)
        )"""
    )
    c.execute("CREATE INDEX IF NOT EXISTS memberships_by_user_workspace "
              "ON memberships(user_id, workspace_id)")
    assistant_columns = {row[1] for row in c.execute("PRAGMA table_info(assistants)")}
    if "workspace_id" not in assistant_columns:
        c.execute("ALTER TABLE assistants ADD COLUMN workspace_id INTEGER REFERENCES workspaces(id)")

    users = c.execute(
        "SELECT id, email, subscription_tier, message_credits_remaining FROM users"
    ).fetchall()
    now = time.time()
    for user in users:
        c.execute(
            """INSERT OR IGNORE INTO workspaces
                (name, subscription_tier, message_credits_remaining, created_by, created_at)
                VALUES (?, ?, ?, ?, ?)""",
            ("My workspace", user["subscription_tier"],
             user["message_credits_remaining"], user["id"], now),
        )
        workspace = c.execute(
            "SELECT id FROM workspaces WHERE created_by = ? ORDER BY id LIMIT 1", (user["id"],)
        ).fetchone()
        workspace_id = workspace["id"]
        c.execute(
            "INSERT OR IGNORE INTO memberships (workspace_id, user_id, role, created_at) "
            "VALUES (?, ?, 'client_owner', ?)", (workspace_id, user["id"], now),
        )
        c.execute(
            "UPDATE assistants SET workspace_id = ? WHERE user_id = ? AND workspace_id IS NULL",
            (workspace_id, user["id"]),
        )

    c.execute("CREATE INDEX IF NOT EXISTS assistants_by_workspace ON assistants(workspace_id, updated_at)")
    c.execute(
        """CREATE TRIGGER IF NOT EXISTS assistants_workspace_required_insert
            BEFORE INSERT ON assistants WHEN NEW.workspace_id IS NULL
            BEGIN SELECT RAISE(ABORT, 'assistant workspace is required'); END"""
    )
    c.execute(
        """CREATE TRIGGER IF NOT EXISTS assistants_workspace_required_update
            BEFORE UPDATE OF workspace_id ON assistants WHEN NEW.workspace_id IS NULL
            BEGIN SELECT RAISE(ABORT, 'assistant workspace is required'); END"""
    )

    c.execute("DROP TRIGGER IF EXISTS credit_ledger_no_update")
    for table in ("api_usage_logs", "api_usage_reservations", "credit_ledger",
                  "execution_reservations"):
        columns = {row[1] for row in c.execute(f"PRAGMA table_info({table})")}
        if "workspace_id" not in columns:
            c.execute(f"ALTER TABLE {table} ADD COLUMN workspace_id INTEGER")

    c.execute(
        """UPDATE api_usage_logs
            SET workspace_id = COALESCE(
                (SELECT a.workspace_id FROM assistants a WHERE a.id = api_usage_logs.assistant_id),
                (SELECT m.workspace_id FROM memberships m WHERE m.user_id = api_usage_logs.user_id
                    AND m.role = 'client_owner' ORDER BY m.workspace_id LIMIT 1)
            )
            WHERE workspace_id IS NULL"""
    )
    for table in ("api_usage_reservations", "credit_ledger", "execution_reservations"):
        c.execute(
            f"""UPDATE {table} SET workspace_id = (
                SELECT m.workspace_id FROM memberships m
                WHERE m.user_id = {table}.user_id AND m.role = 'client_owner'
                ORDER BY m.workspace_id LIMIT 1
            ) WHERE workspace_id IS NULL"""
        )
    c.execute(
        """CREATE TRIGGER IF NOT EXISTS credit_ledger_no_update
            BEFORE UPDATE ON credit_ledger
            BEGIN SELECT RAISE(ABORT, 'credit_ledger is append-only'); END"""
    )

    c.execute(
        """CREATE TABLE IF NOT EXISTS audit_log (
            id INTEGER PRIMARY KEY,
            workspace_id INTEGER NOT NULL,
            actor_user_id INTEGER,
            action TEXT NOT NULL,
            entity_type TEXT NOT NULL,
            entity_id TEXT,
            details_json TEXT NOT NULL DEFAULT '{}',
            created_at REAL NOT NULL
        )"""
    )
    c.execute(
        """CREATE TRIGGER IF NOT EXISTS audit_log_no_update
            BEFORE UPDATE ON audit_log
            BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END"""
    )
    c.execute(
        """CREATE TRIGGER IF NOT EXISTS audit_log_no_delete
            BEFORE DELETE ON audit_log
            BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END"""
    )
    c.execute("CREATE INDEX IF NOT EXISTS audit_log_by_workspace_created "
              "ON audit_log(workspace_id, created_at)")

    c.execute(
        """CREATE INDEX IF NOT EXISTS credit_ledger_by_workspace_created
            ON credit_ledger(workspace_id, created_at)"""
    )
    c.execute(
        """CREATE UNIQUE INDEX IF NOT EXISTS credit_ledger_request_reason
            ON credit_ledger(workspace_id, request_id, reason)
            WHERE workspace_id IS NOT NULL"""
    )
    c.execute(
        """CREATE UNIQUE INDEX IF NOT EXISTS execution_reservations_by_workspace_request
            ON execution_reservations(workspace_id, request_id)
            WHERE workspace_id IS NOT NULL"""
    )
    c.execute(
        """CREATE INDEX IF NOT EXISTS api_usage_logs_by_workspace_created
            ON api_usage_logs(workspace_id, created_at)"""
    )


def upgrade_4(c: sqlite3.Connection) -> None:
    statements = (
        """CREATE TABLE IF NOT EXISTS conversations (
            id TEXT PRIMARY KEY,
            workspace_id INTEGER NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
            agent_id TEXT NOT NULL REFERENCES assistants(id) ON DELETE CASCADE,
            channel TEXT NOT NULL CHECK (channel IN ('web_chat', 'sms', 'email', 'offline')),
            status TEXT NOT NULL CHECK (status IN
                ('active', 'needs_human', 'human_active', 'resolved', 'held_for_review')),
            ai_disclosed_at REAL,
            end_customer_contact BLOB,
            consent_at REAL,
            created_at REAL NOT NULL,
            closed_at REAL,
            CHECK (end_customer_contact IS NULL OR consent_at IS NOT NULL)
        )""",
        "CREATE INDEX IF NOT EXISTS conversations_by_workspace_status "
        "ON conversations(workspace_id, status, created_at)",
        """CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY,
            conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
            sender TEXT NOT NULL CHECK (sender IN ('end_customer', 'ai', 'human')),
            content BLOB NOT NULL,
            review_status TEXT NOT NULL DEFAULT 'none'
                CHECK (review_status IN ('none', 'held', 'approved', 'edited', 'rejected')),
            reviewed_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
            reviewed_at REAL,
            model_used TEXT,
            created_at REAL NOT NULL
        )""",
        "CREATE INDEX IF NOT EXISTS messages_by_conversation_created "
        "ON messages(conversation_id, created_at)",
        """CREATE TABLE IF NOT EXISTS escalations (
            id INTEGER PRIMARY KEY,
            conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
            reason TEXT NOT NULL CHECK (reason IN
                ('low_confidence', 'restricted_topic', 'customer_request', 'policy_rule', 'error')),
            summary BLOB NOT NULL,
            assigned_to INTEGER REFERENCES users(id) ON DELETE SET NULL,
            status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'assigned', 'resolved')),
            created_at REAL NOT NULL,
            resolved_at REAL
        )""",
        "CREATE INDEX IF NOT EXISTS escalations_by_status_created "
        "ON escalations(status, created_at)",
        """CREATE TABLE IF NOT EXISTS risk_rules (
            id INTEGER PRIMARY KEY,
            agent_id TEXT NOT NULL REFERENCES assistants(id) ON DELETE CASCADE,
            category TEXT NOT NULL CHECK (category IN
                ('pricing', 'refunds', 'legal', 'medical', 'commitments', 'custom')),
            trigger_text TEXT NOT NULL,
            mode TEXT NOT NULL CHECK (mode IN ('escalate', 'hold_for_approval')),
            enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            UNIQUE (agent_id, category, trigger_text)
        )""",
        """CREATE TABLE IF NOT EXISTS corrections (
            id INTEGER PRIMARY KEY,
            message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
            reviewer_note BLOB NOT NULL,
            suggested_rule_text BLOB NOT NULL,
            status TEXT NOT NULL DEFAULT 'proposed'
                CHECK (status IN ('proposed', 'accepted', 'rejected')),
            proposed_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
            reviewed_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
            created_at REAL NOT NULL,
            reviewed_at REAL
        )""",
        """CREATE TABLE IF NOT EXISTS eval_cases (
            id INTEGER PRIMARY KEY,
            agent_id TEXT NOT NULL REFERENCES assistants(id) ON DELETE CASCADE,
            question BLOB NOT NULL,
            expected_behavior TEXT NOT NULL CHECK (expected_behavior IN ('answer', 'refuse', 'escalate')),
            expected_facts BLOB,
            pass_criteria BLOB NOT NULL,
            source TEXT NOT NULL DEFAULT 'manual',
            enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        )""",
        """CREATE TABLE IF NOT EXISTS eval_runs (
            id INTEGER PRIMARY KEY,
            agent_id TEXT NOT NULL REFERENCES assistants(id) ON DELETE CASCADE,
            status TEXT NOT NULL CHECK (status IN ('running', 'passed', 'failed', 'error')),
            pass_rate REAL CHECK (pass_rate IS NULL OR (pass_rate >= 0 AND pass_rate <= 1)),
            deviation_notes BLOB,
            latency_ms INTEGER,
            cost_usd REAL NOT NULL DEFAULT 0 CHECK (cost_usd >= 0),
            started_at REAL NOT NULL,
            completed_at REAL
        )""",
        "CREATE INDEX IF NOT EXISTS eval_runs_by_agent_started "
        "ON eval_runs(agent_id, started_at)",
        """CREATE TABLE IF NOT EXISTS eval_run_cases (
            id INTEGER PRIMARY KEY,
            run_id INTEGER NOT NULL REFERENCES eval_runs(id) ON DELETE CASCADE,
            case_id INTEGER REFERENCES eval_cases(id) ON DELETE SET NULL,
            passed INTEGER NOT NULL CHECK (passed IN (0, 1)),
            deviation_notes BLOB,
            latency_ms INTEGER,
            cost_usd REAL NOT NULL DEFAULT 0 CHECK (cost_usd >= 0),
            created_at REAL NOT NULL
        )""",
        "CREATE INDEX IF NOT EXISTS eval_run_cases_by_run ON eval_run_cases(run_id, id)",
    )
    for statement in statements:
        c.execute(statement)


USAGE_KINDS_V5 = ("live_chat", "test_drive", "setup_helper", "demo_site", "eval", "handoff_summary",
                  "correction", "offline_draft", "trial")


def _rebuild_usage_logs(c: sqlite3.Connection, kinds: tuple[str, ...]) -> None:
    """SQLite can't alter a CHECK constraint, so copy the table (no rows are dropped unless downgrading)."""
    allowed = ", ".join(f"'{k}'" for k in kinds)
    for index in ("api_usage_logs_by_user_created", "api_usage_logs_by_assistant_created",
                  "api_usage_logs_by_workspace_created"):
        c.execute(f"DROP INDEX IF EXISTS {index}")
    c.execute("ALTER TABLE api_usage_logs RENAME TO api_usage_logs_rebuild")
    c.execute(
        f"""CREATE TABLE api_usage_logs (
            id INTEGER PRIMARY KEY,
            user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
            assistant_id TEXT,
            request_id TEXT NOT NULL UNIQUE,
            model TEXT NOT NULL,
            input_tokens INTEGER NOT NULL DEFAULT 0 CHECK (input_tokens >= 0),
            output_tokens INTEGER NOT NULL DEFAULT 0 CHECK (output_tokens >= 0),
            cache_read_tokens INTEGER NOT NULL DEFAULT 0 CHECK (cache_read_tokens >= 0),
            cache_creation_tokens INTEGER NOT NULL DEFAULT 0 CHECK (cache_creation_tokens >= 0),
            cost_usd REAL NOT NULL DEFAULT 0 CHECK (cost_usd >= 0),
            kind TEXT NOT NULL CHECK (kind IN ({allowed})),
            status TEXT NOT NULL CHECK (status IN ('success', 'failed')),
            created_at REAL NOT NULL,
            workspace_id INTEGER
        )"""
    )
    c.execute(
        f"""INSERT INTO api_usage_logs (id, user_id, assistant_id, request_id, model, input_tokens,
                output_tokens, cache_read_tokens, cache_creation_tokens, cost_usd, kind, status,
                created_at, workspace_id)
            SELECT id, user_id, assistant_id, request_id, model, input_tokens, output_tokens,
                cache_read_tokens, cache_creation_tokens, cost_usd, kind, status, created_at, workspace_id
            FROM api_usage_logs_rebuild WHERE kind IN ({allowed})"""
    )
    c.execute("DROP TABLE api_usage_logs_rebuild")
    c.execute("CREATE INDEX api_usage_logs_by_user_created ON api_usage_logs(user_id, created_at)")
    c.execute("CREATE INDEX api_usage_logs_by_assistant_created ON api_usage_logs(assistant_id, created_at)")
    c.execute("CREATE INDEX api_usage_logs_by_workspace_created ON api_usage_logs(workspace_id, created_at)")


UPGRADE_5_COLUMNS = (
    ("workspaces", "ai_disclosure_text", "TEXT NOT NULL DEFAULT ''"),
    ("workspaces", "notify_emails", "TEXT NOT NULL DEFAULT '[]'"),
    ("workspaces", "hide_branding", "INTEGER NOT NULL DEFAULT 0"),
    ("workspaces", "billing_status", "TEXT NOT NULL DEFAULT 'none'"),
    ("workspaces", "stripe_customer_id", "TEXT"),
    ("workspaces", "stripe_subscription_id", "TEXT"),
    ("workspaces", "grace_until", "REAL"),
    ("workspaces", "billing_event_created", "INTEGER NOT NULL DEFAULT 0"),
    ("workspaces", "held_sla_minutes", "INTEGER NOT NULL DEFAULT 0"),
    ("assistants", "delivery_mode", "TEXT NOT NULL DEFAULT 'approve_first'"),
    ("assistants", "go_live_approved_at", "REAL"),
    ("assistants", "go_live_approved_by", "INTEGER"),
    ("assistants", "go_live_config_hash", "TEXT"),
    ("assistants", "custom_rules", "TEXT NOT NULL DEFAULT '[]'"),
    ("conversations", "visitor_token_hash", "TEXT"),
    ("conversations", "updated_at", "REAL"),
    ("messages", "rating", "TEXT"),
    ("messages", "rated_by", "INTEGER"),
    ("messages", "sla_notified_at", "REAL"),
    ("messages", "delivered_at", "REAL"),
    ("messages", "answered", "INTEGER"),
    ("eval_runs", "config_hash", "TEXT"),
    ("eval_runs", "triggered_by", "TEXT"),
    ("eval_runs", "error", "TEXT"),
    ("eval_run_cases", "reply", "TEXT"),
)


def upgrade_5(c: sqlite3.Connection) -> None:
    for table, name, kind in UPGRADE_5_COLUMNS:
        have = {row[1] for row in c.execute(f"PRAGMA table_info({table})")}
        if name not in have:
            c.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
    c.execute("UPDATE conversations SET updated_at = created_at WHERE updated_at IS NULL")
    _rebuild_usage_logs(c, USAGE_KINDS_V5)
    c.execute(
        """CREATE TABLE IF NOT EXISTS notification_outbox (
            id INTEGER PRIMARY KEY,
            workspace_id INTEGER REFERENCES workspaces(id) ON DELETE CASCADE,
            kind TEXT NOT NULL,
            recipient TEXT NOT NULL,
            subject TEXT NOT NULL,
            body BLOB NOT NULL,
            dedupe_key TEXT UNIQUE,
            attempts INTEGER NOT NULL DEFAULT 0,
            next_attempt_at REAL NOT NULL,
            sent_at REAL,
            failed_at REAL,
            last_error TEXT,
            created_at REAL NOT NULL
        )"""
    )
    c.execute("CREATE INDEX IF NOT EXISTS notification_outbox_due "
              "ON notification_outbox(sent_at, failed_at, next_attempt_at)")
    c.execute(
        """CREATE TABLE IF NOT EXISTS onboarding_checks (
            workspace_id INTEGER NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
            agent_id TEXT NOT NULL REFERENCES assistants(id) ON DELETE CASCADE,
            item TEXT NOT NULL,
            checked_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
            checked_at REAL NOT NULL,
            PRIMARY KEY (workspace_id, agent_id, item)
        )"""
    )
    c.execute(
        """CREATE TABLE IF NOT EXISTS operator_notes (
            id INTEGER PRIMARY KEY,
            workspace_id INTEGER NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
            author_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
            body BLOB NOT NULL,
            created_at REAL NOT NULL
        )"""
    )
    c.execute("CREATE INDEX IF NOT EXISTS conversations_by_agent_updated "
              "ON conversations(agent_id, updated_at)")
    c.execute("CREATE INDEX IF NOT EXISTS escalations_by_conversation ON escalations(conversation_id)")
    c.execute("CREATE INDEX IF NOT EXISTS messages_by_review ON messages(review_status, created_at)")
    c.execute("CREATE INDEX IF NOT EXISTS trial_sessions_by_ip ON trial_sessions(ip_hash, expires_at)")


def rollback_5(c: sqlite3.Connection) -> None:
    for table in ("notification_outbox", "onboarding_checks", "operator_notes"):
        if c.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
            raise RuntimeError("Cannot roll back migration 5 after notifications, checklists or notes exist.")
    for table in ("api_usage_logs", "waitlist_requests", "conversations", "eval_runs"):
        if c.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
            raise RuntimeError("Cannot roll back migration 5 after usage or waitlist data has been collected.")
    c.execute("BEGIN IMMEDIATE")
    try:
        for index in ("conversations_by_agent_updated", "escalations_by_conversation",
                      "messages_by_review", "trial_sessions_by_ip", "notification_outbox_due"):
            c.execute(f"DROP INDEX IF EXISTS {index}")
        for table in ("notification_outbox", "onboarding_checks", "operator_notes"):
            c.execute(f"DROP TABLE {table}")
        _rebuild_usage_logs(c, ("live_chat", "test_drive", "setup_helper", "demo_site"))
        for table, name, _ in reversed(UPGRADE_5_COLUMNS):
            c.execute(f"ALTER TABLE {table} DROP COLUMN {name}")
        c.execute("DELETE FROM schema_migrations WHERE version = 5")
        c.execute("COMMIT")
    except Exception:
        c.execute("ROLLBACK")
        raise


TICKET_STAGES = ("new", "contacted", "quoted", "won", "lost")
UPGRADE_6_COLUMNS = (
    ("escalations", "stage",
     "TEXT NOT NULL DEFAULT 'new' CHECK (stage IN ('new', 'contacted', 'quoted', 'won', 'lost'))"),
    ("escalations", "value_usd", "REAL"),
    ("escalations", "due_at", "REAL"),
    ("escalations", "kind", "TEXT NOT NULL DEFAULT 'support' CHECK (kind IN ('support', 'custom_request'))"),
    ("escalations", "sla_notified_at", "REAL"),
)
REPLY_WITHIN_S = 24 * 3600


def upgrade_6(c: sqlite3.Connection) -> None:
    """Escalations become tickets: a pipeline stage, an optional deal value, and a reply-by time."""
    for table, name, kind in UPGRADE_6_COLUMNS:
        have = {row[1] for row in c.execute(f"PRAGMA table_info({table})")}
        if name not in have:
            c.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
    c.execute("UPDATE escalations SET due_at = created_at + ? WHERE due_at IS NULL", (REPLY_WITHIN_S,))
    c.execute("CREATE INDEX IF NOT EXISTS escalations_by_stage ON escalations(stage, due_at)")


def rollback_6(c: sqlite3.Connection) -> None:
    if c.execute("SELECT 1 FROM escalations WHERE stage != 'new' OR value_usd IS NOT NULL "
                 "OR kind != 'support' LIMIT 1").fetchone():
        raise RuntimeError("Cannot roll back migration 6 after ticket stages, values or custom requests exist.")
    c.execute("BEGIN IMMEDIATE")
    try:
        c.execute("DROP INDEX IF EXISTS escalations_by_stage")
        for table, name, _ in reversed(UPGRADE_6_COLUMNS):
            c.execute(f"ALTER TABLE {table} DROP COLUMN {name}")
        c.execute("DELETE FROM schema_migrations WHERE version = 6")
        c.execute("COMMIT")
    except Exception:
        c.execute("ROLLBACK")
        raise


UPGRADE_7_COLUMNS = (
    ("conversations", "version", "INTEGER"),
    ("conversations", "variant", "TEXT CHECK (variant IN ('a', 'b'))"),
)


def upgrade_7(c: sqlite3.Connection) -> None:
    """Remember which live version, and which greeting (A or B), each conversation started under."""
    for table, name, kind in UPGRADE_7_COLUMNS:
        have = {row[1] for row in c.execute(f"PRAGMA table_info({table})")}
        if name not in have:
            c.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")


def rollback_7(c: sqlite3.Connection) -> None:
    if c.execute("SELECT 1 FROM conversations WHERE version IS NOT NULL OR variant IS NOT NULL LIMIT 1").fetchone():
        raise RuntimeError("Cannot roll back migration 7 after conversations recorded a version or greeting variant.")
    c.execute("BEGIN IMMEDIATE")
    try:
        for table, name, _ in reversed(UPGRADE_7_COLUMNS):
            c.execute(f"ALTER TABLE {table} DROP COLUMN {name}")
        c.execute("DELETE FROM schema_migrations WHERE version = 7")
        c.execute("COMMIT")
    except Exception:
        c.execute("ROLLBACK")
        raise


def migrate(c: sqlite3.Connection) -> None:
    # SQLite re-checks every view on ALTER TABLE, so schema changes run without the access view.
    c.execute("DROP VIEW IF EXISTS temp.active_memberships")
    c.execute("CREATE TABLE IF NOT EXISTS schema_migrations "
              "(version INTEGER PRIMARY KEY, applied_at REAL NOT NULL)")
    applied = {row[0] for row in c.execute("SELECT version FROM schema_migrations")}
    for version, statements in (
        (1, UPGRADE_1),
        (2, None),
        (3, None),
        (4, None),
        (5, None),
        (6, None),
        (7, None),
    ):
        if version in applied:
            continue
        c.execute("BEGIN IMMEDIATE")
        try:
            if version == 1:
                for statement in statements or ():
                    c.execute(statement)
                c.execute("UPDATE users SET message_credits_remaining = 5 WHERE message_credits_remaining = 0")
                c.execute(
                    "INSERT INTO credit_ledger (user_id, delta, reason, request_id, created_at) "
                    "SELECT id, 5, 'plan_grant', 'initial-free-credits:' || id, ? "
                    "FROM users WHERE message_credits_remaining = 5",
                    (time.time(),),
                )
            elif version == 2:
                upgrade_2(c)
            elif version == 3:
                upgrade_3(c)
            elif version == 4:
                upgrade_4(c)
            elif version == 5:
                upgrade_5(c)
            elif version == 6:
                upgrade_6(c)
            else:
                upgrade_7(c)
            c.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                      (version, time.time()))
            c.execute("COMMIT")
        except Exception:
            c.execute("ROLLBACK")
            raise


def rollback_latest(c: sqlite3.Connection) -> bool:
    """Roll back an empty migration in tests; refuse to discard collected usage or waitlist data."""
    c.execute("DROP VIEW IF EXISTS temp.active_memberships")     # see migrate()
    row = c.execute("SELECT version FROM schema_migrations ORDER BY version DESC LIMIT 1").fetchone()
    if not row:
        return False
    if row[0] == 7:
        rollback_7(c)
        return True
    if row[0] == 6:
        rollback_6(c)
        return True
    if row[0] == 5:
        rollback_5(c)
        return True
    if row[0] == 4:
        for table in ("api_usage_logs", "waitlist_requests", "audit_log"):
            if c.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
                raise RuntimeError("Cannot roll back migration 4 after usage or waitlist data has been collected.")
        for table in ("conversations", "messages", "escalations", "risk_rules", "corrections",
                      "eval_cases", "eval_runs", "eval_run_cases"):
            if c.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
                raise RuntimeError("Cannot roll back migration 4 after conversation or evaluation data has been collected.")
        c.execute("BEGIN IMMEDIATE")
        try:
            for index in ("eval_run_cases_by_run", "eval_runs_by_agent_started",
                          "escalations_by_status_created", "messages_by_conversation_created",
                          "conversations_by_workspace_status"):
                c.execute(f"DROP INDEX IF EXISTS {index}")
            for table in ("eval_run_cases", "eval_runs", "eval_cases", "corrections",
                          "risk_rules", "escalations", "messages", "conversations"):
                c.execute(f"DROP TABLE {table}")
            c.execute("DELETE FROM schema_migrations WHERE version = 4")
            c.execute("COMMIT")
        except Exception:
            c.execute("ROLLBACK")
            raise
        return True
    if row[0] == 3:
        if c.execute("SELECT 1 FROM audit_log LIMIT 1").fetchone():
            raise RuntimeError("Cannot roll back migration 3 after audit, usage or waitlist data has been collected.")
        if c.execute(
            "SELECT 1 FROM execution_reservations WHERE workspace_id IS NOT NULL LIMIT 1"
        ).fetchone():
            raise RuntimeError("Cannot roll back migration 3 after workspace executions have started.")
        c.execute("BEGIN IMMEDIATE")
        try:
            c.execute("DROP INDEX IF EXISTS execution_reservations_by_workspace_request")
            c.execute("DROP INDEX IF EXISTS credit_ledger_request_reason")
            c.execute("DROP INDEX IF EXISTS memberships_by_user_workspace")
            c.execute("DROP INDEX IF EXISTS api_usage_logs_by_workspace_created")
            c.execute("DROP INDEX IF EXISTS credit_ledger_by_workspace_created")
            c.execute("DROP INDEX IF EXISTS audit_log_by_workspace_created")
            c.execute("DROP TRIGGER IF EXISTS audit_log_no_delete")
            c.execute("DROP TRIGGER IF EXISTS audit_log_no_update")
            c.execute("DROP TABLE audit_log")
            c.execute("DROP TRIGGER IF EXISTS assistants_workspace_required_update")
            c.execute("DROP TRIGGER IF EXISTS assistants_workspace_required_insert")
            c.execute("DROP INDEX IF EXISTS assistants_by_workspace")
            c.execute("ALTER TABLE execution_reservations DROP COLUMN workspace_id")
            c.execute("ALTER TABLE credit_ledger DROP COLUMN workspace_id")
            c.execute("ALTER TABLE api_usage_reservations DROP COLUMN workspace_id")
            c.execute("ALTER TABLE api_usage_logs DROP COLUMN workspace_id")
            c.execute("ALTER TABLE assistants DROP COLUMN workspace_id")
            c.execute("DROP TABLE memberships")
            c.execute("DROP TABLE workspaces")
            c.execute("DELETE FROM schema_migrations WHERE version = 3")
            c.execute("COMMIT")
        except Exception:
            c.execute("ROLLBACK")
            raise
        return True
    if row[0] == 2:
        for table in ("api_usage_logs", "api_usage_reservations", "test_drive_reservations",
                      "waitlist_requests"):
            if c.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
                raise RuntimeError("Cannot roll back migration 2 after usage or waitlist data has been collected.")
        c.execute("BEGIN IMMEDIATE")
        try:
            c.execute("DROP INDEX IF EXISTS test_drive_reservations_by_user_day")
            c.execute("DROP TABLE test_drive_reservations")
            c.execute("DROP INDEX IF EXISTS api_usage_reservations_by_user_day")
            c.execute("DROP TABLE api_usage_reservations")
            c.execute("DROP INDEX IF EXISTS api_usage_logs_by_user_created")
            c.execute("DROP INDEX IF EXISTS api_usage_logs_by_assistant_created")
            c.execute("DROP TABLE api_usage_logs")
            c.execute("ALTER TABLE api_usage_logs_v1_archive RENAME TO api_usage_logs")
            c.execute("CREATE INDEX api_usage_logs_by_user_created ON api_usage_logs(user_id, created_at)")
            c.execute("ALTER TABLE waitlist_requests DROP COLUMN unsubscribe_token_hash")
            c.execute("ALTER TABLE waitlist_requests DROP COLUMN unsubscribed_at")
            c.execute("ALTER TABLE waitlist_requests DROP COLUMN notified_at")
            c.execute("DELETE FROM schema_migrations WHERE version = 2")
            c.execute("COMMIT")
        except Exception:
            c.execute("ROLLBACK")
            raise
        return True
    if row[0] != 1:
        return False
    c.execute("BEGIN IMMEDIATE")
    try:
        for statement in DOWNGRADE_1:
            c.execute(statement)
        c.execute("DELETE FROM schema_migrations WHERE version = 1")
        c.execute("COMMIT")
    except Exception:
        c.execute("ROLLBACK")
        raise
    return True
