"""Operator maintenance of every agent in the vault, across all workspaces.

Everything here is for the platform operator while their session is unlocked by the authenticator.
The routes in web/console.py reach this only through their `operator()` check (403 with
MFA_REQUIRED_MESSAGE when locked), and each method here refuses again on its own, so a route that
forgot the check still could not use it.

Every change writes one `vault.agent.<action>` audit row in the agent's workspace: who (the operator),
what (action + agent + details) and when (the audit row's timestamp). Reading the list is not logged.
"""
import json
import time

from . import access
from .accounts import AccountError
from .publishing import STATUSES, new_site_key


class VaultError(ValueError):
    """Something the operator can fix; the message is safe to show."""


class VaultLocked(PermissionError):
    """The caller is not an operator, or their session has not entered an authenticator code."""


class VaultAgents:
    def __init__(self, store, inbox):
        self.store = store
        self.inbox = inbox

    # ------------------------------------------------------------------ guard
    def _require(self, actor_id: int) -> None:
        if access.LOCKED_OPERATOR.get() == actor_id or not self.store.is_operator(actor_id):
            raise VaultLocked("Enter your authenticator code to unlock operator tools.")

    def _agent_row(self, aid: str) -> dict:
        with self.store._conn() as c:
            row = c.execute("SELECT a.id, a.workspace_id, a.user_id, a.build_json, a.delivery_mode, a.updated_at, "
                            "w.name AS workspace_name, p.status AS publication_status "
                            "FROM assistants a JOIN workspaces w ON w.id = a.workspace_id "
                            "LEFT JOIN publications p ON p.assistant_id = a.id WHERE a.id = ?", (aid,)).fetchone()
        if not row:
            raise VaultError("That assistant doesn't exist.")
        return dict(row)

    def _audit(self, actor_id: int, wid: int, action: str, aid: str, details: dict | None = None) -> None:
        self.store.log_audit(actor_id, wid, f"vault.agent.{action}", "assistant", aid, details)

    # ------------------------------------------------------------------ read
    def list_all(self, actor_id: int) -> list[dict]:
        """Every agent in every workspace. Summary fields only: no knowledge text or rules."""
        self._require(actor_id)
        with self.store._conn() as c:
            rows = c.execute(
                "SELECT a.id, a.workspace_id, w.name AS workspace_name, w.managed_by_operator, a.build_json, "
                "a.delivery_mode, a.created_at, a.updated_at, p.status AS publication_status, "
                "COALESCE(b.status, 'inactive') AS billing_status, "
                "(SELECT u.email FROM memberships m JOIN users u ON u.id = m.user_id "
                " WHERE m.workspace_id = w.id AND m.role = 'client_owner' ORDER BY m.created_at LIMIT 1) AS owner_email "
                "FROM assistants a JOIN workspaces w ON w.id = a.workspace_id "
                "LEFT JOIN publications p ON p.assistant_id = a.id "
                "LEFT JOIN assistant_billing b ON b.assistant_id = a.id "
                "ORDER BY w.name COLLATE NOCASE, a.created_at").fetchall()
        out = []
        for r in rows:
            build = json.loads(r["build_json"])
            out.append({"id": r["id"], "workspace_id": r["workspace_id"], "workspace": r["workspace_name"],
                        "managed": bool(r["managed_by_operator"]), "owner_email": r["owner_email"],
                        "name": build.get("name") or "", "base": build.get("base") or "",
                        "delivery_mode": r["delivery_mode"], "billing_status": r["billing_status"],
                        "published": r["publication_status"],      # None, "live" or "paused"
                        "created_at": r["created_at"], "updated_at": r["updated_at"]})
        return out

    def get(self, actor_id: int, aid: str) -> dict:
        self._require(actor_id)
        row = self._agent_row(aid)
        agent = self.inbox.agent(row["workspace_id"], aid)
        return {"id": aid, "workspace_id": row["workspace_id"], "workspace": row["workspace_name"],
                "build": agent["build"], "custom_rules": agent["custom_rules"],
                "delivery_mode": agent["delivery_mode"], "published": row["publication_status"]}

    # ------------------------------------------------------------------ change
    def edit(self, actor_id: int, aid: str, build: dict | None = None, delivery_mode: str | None = None) -> dict:
        self._require(actor_id)
        row = self._agent_row(aid)
        wid = row["workspace_id"]
        if build is None and delivery_mode is None:
            raise VaultError("Nothing to change.")
        changed = []
        if build is not None:
            # update_assistant re-validates the build and refuses a price change on a paid assistant.
            if self.store.update_assistant(actor_id, aid, build=build) is None:
                raise VaultError("That assistant isn't available to edit.")
            changed.append("build")
        if delivery_mode is not None:
            self.inbox.set_delivery_mode(actor_id, wid, aid, delivery_mode)
            changed.append("delivery_mode")
        self._audit(actor_id, wid, "edited", aid, {"changed": changed})
        return self.get(actor_id, aid)

    def set_paused(self, actor_id: int, aid: str, paused: bool) -> dict:
        self._require(actor_id)
        row = self._agent_row(aid)
        if row["publication_status"] is None:
            raise VaultError("That assistant isn't published, so there is nothing to pause or resume.")
        status = "paused" if paused else "live"
        assert status in STATUSES
        with self.store._conn() as c:
            c.execute("UPDATE publications SET status = ?, updated_at = ? WHERE assistant_id = ?",
                      (status, time.time(), aid))
        self._audit(actor_id, row["workspace_id"], "paused" if paused else "resumed", aid,
                    {"from": row["publication_status"], "to": status})
        return {"id": aid, "published": status}

    def rotate_key(self, actor_id: int, aid: str) -> dict:
        """New website install key. The old embed code stops working at once."""
        self._require(actor_id)
        row = self._agent_row(aid)
        if row["publication_status"] is None:
            raise VaultError("That assistant isn't published, so it has no install key to rotate.")
        key = new_site_key()
        with self.store._conn() as c:
            c.execute("UPDATE publications SET site_key = ?, updated_at = ? WHERE assistant_id = ?",
                      (key, time.time(), aid))
            c.execute("DELETE FROM widget_sightings WHERE assistant_id = ?", (aid,))
        self._audit(actor_id, row["workspace_id"], "key_rotated", aid)      # the key itself is never logged
        return {"id": aid, "site_key": key}

    def delete(self, actor_id: int, aid: str) -> None:
        self._require(actor_id)
        row = self._agent_row(aid)
        try:
            deleted = self.store.delete_assistant(actor_id, aid)
        except AccountError as exc:       # for example an active subscription that must be canceled first
            raise VaultError(str(exc)) from None
        if not deleted:
            raise VaultError("That assistant couldn't be deleted.")
        self._audit(actor_id, row["workspace_id"], "deleted", aid, {"name": json.loads(row["build_json"]).get("name") or ""})
