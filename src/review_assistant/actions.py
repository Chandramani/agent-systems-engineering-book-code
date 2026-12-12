"""Bridge the real local brief to the retained fake-calendar executor.

Trusted host methods grant/revoke; dispatch is a separate proposal boundary.
This serial local adapter is not a distributed authorization transaction.
"""
from datetime import datetime, timedelta
from anton_actions.executor import Executor
from anton_actions.model import normalize
from .document_tools import digest


class CalendarAction:
    def __init__(self, project, sources, ledger, provider):
        self.project, self.sources, self.ledger, self.provider = project, sources, ledger, provider
        self.grants = {}  # Local session only; restart requires a new host decision.

    def propose(self):
        task = self.project.store.load("review-1").task
        doc = self.project.documents.read(task["principal"], self.project.current["document_id"])
        event = self.sources.call(task, "verify_event", {"event_id": task["event_id"]})
        if (event["status"] != "ok" or event["event"]["start"] != doc["brief"]["meeting_start"]
                or event["event"]["revision"] != doc["brief"]["event_revision"]):
            raise ValueError("Current event evidence must agree with the brief")
        start = datetime.fromisoformat(doc["brief"]["meeting_start"]) + timedelta(days=7)
        payload = normalize({"calendar_id": "personal@example.test", "title": "Follow-up to review event-1",
            "start": start.isoformat(), "end": (start + timedelta(minutes=30)).isoformat(),
            "attendees": [], "send_updates": "none"})
        return {"principal": task["principal"], "source_task_id": task["task_id"],
                "document_id": doc["document"]["document_id"], "revision": doc["document"]["revision"],
                "action_id": "review-1:follow-up", "payload": payload}

    def grant(self, proposal, *, expires, now):
        # This is an explicit trusted user-control event, not a model tool.
        if proposal != self.propose() or expires <= now:
            raise ValueError("Grant must bind the current exact proposal")
        self.grants[proposal["action_id"]] = {"digest": digest(proposal), "expires": expires, "active": True}

    def revoke(self, action_id):
        self.grants[action_id]["active"] = False

    def _permitted(self, proposal, now):
        grant = self.grants.get(proposal["action_id"])
        return bool(grant and grant["active"] and now < grant["expires"]
                    and grant["digest"] == digest(proposal))

    def dispatch(self, proposal, *, now):
        try:
            permitted = self._permitted(proposal, now) and proposal == self.propose()
        except (ValueError, PermissionError):
            permitted = False
        if not permitted:
            return {"state": "denied", "reason": "stale_or_unapproved"}
        grant = self.grants[proposal["action_id"]]
        self.ledger.accept(proposal["principal"], proposal["action_id"], "review-1/follow-up",
            proposal["payload"], grant["digest"], grant["expires"], now)
        return Executor(self.ledger, self.provider).execute(proposal["principal"], proposal["action_id"], now)

    def recover(self, proposal, *, now):
        # Expiry/revocation blocks recovery that might write. Existing IDs remain.
        if not self._permitted(proposal, now):
            return {"state": "needs_review", "reason": "recovery_authority_unavailable"}
        return Executor(self.ledger, self.provider).reconcile(proposal["principal"], proposal["action_id"], now)
