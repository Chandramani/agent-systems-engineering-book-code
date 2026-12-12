"""Application-owned execution; the model cannot select recovery transitions."""

import json

from .model import DefinitiveNoEffect, ProcessCrash


class Executor:
    def __init__(self, ledger, provider):
        self.ledger, self.provider = ledger, provider

    def _call(self, action, now, crash_after=False):
        if now >= action["approved_until"]:
            self.ledger.finish(action, "needs_review", now, "Approval expired; no write attempted")
            return
        self.ledger.begin_attempt(action, now)
        try:
            result = self.provider.create(json.loads(action["payload"]), action["provider_key"], now)
            if crash_after:
                raise ProcessCrash("Worker died after remote commit, before local success")
        except DefinitiveNoEffect as exc:
            state = "needs_review" if action["state"] == "reconciling" else "rejected"
            self.ledger.finish(action, state, now, str(exc))
        except Exception as exc:
            self.ledger.finish(action, "unknown", now, str(exc))
        else:
            self.ledger.finish(action, "succeeded", now, "Provider confirmed event", result)

    def execute(self, tenant, action_id, now=0, crash_after=False):
        action = self.ledger.claim(tenant, action_id, "prepared", "executing", now)
        if action:
            self._call(action, now, crash_after)
        return self.ledger.get(tenant, action_id)

    def reconcile(self, tenant, action_id, now, final=False):
        action = self.ledger.claim(tenant, action_id, "unknown", "reconciling", now)
        if not action:
            return self.ledger.get(tenant, action_id)
        try:
            matches = self.provider.lookup(action["provider_key"], now)
        except Exception as exc:
            self.ledger.finish(action, "needs_review" if final else "unknown", now,
                               f"Lookup failed: {exc}")
            return self.ledger.get(tenant, action_id)
        if len(matches) == 1 and matches[0]["payload"] == json.loads(action["payload"]):
            self.ledger.finish(action, "succeeded", now, "Recovered event by exact reference", matches[0])
        elif matches:
            self.ledger.finish(action, "needs_review", now, "Ambiguous or conflicting remote evidence")
        elif (self.provider.keyed and action["first_attempt"] is not None and
              now < action["first_attempt"] + self.provider.retention):
            # Same frozen payload and key. A clock/scheduling margin is needed in a real adapter.
            self._call(action, now)
        else:
            self.ledger.finish(action, "needs_review" if final else "unknown", now,
                               "No conclusive evidence; unsafe to create again")
        return self.ledger.get(tenant, action_id)


def naive_create(provider, payload, key, times=(0, 1)):
    """Retry without supplying a stable provider key: typical opaque create tool."""
    for number, now in enumerate(times):
        try:
            return provider.create(payload, f"{key}-attempt-{number}", now)
        except TimeoutError:
            pass
    return None
