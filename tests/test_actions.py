import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from anton_actions.benchmark import run
from anton_actions.executor import Executor, naive_create
from anton_actions.ledger import Ledger
from anton_actions.model import Conflict, ProcessCrash, sample_event
from anton_actions.provider import FakeCalendar


class ActionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.ledger = Ledger(self.root / "ledger.sqlite")
        self.provider = FakeCalendar(self.root / "provider.sqlite")
        self.executor = Executor(self.ledger, self.provider)
        self.accept()

    def accept(self, tenant="personal", action="a1", step="request-1/calendar", payload=None, until=1000):
        return self.ledger.accept(tenant, action, step, payload or sample_event(), "approved-1", until)

    def test_lost_response_naive_duplicates_events_and_invitations(self):
        self.provider.faults = ["after"]
        naive_create(self.provider, sample_event(), "a1")
        self.assertEqual(self.provider.effects(), {"events": 2, "invitations": 2})

    def test_recovery_returns_original_event(self):
        self.provider.faults = ["after"]
        self.assertEqual(self.executor.execute("personal", "a1")["state"], "unknown")
        recovered = self.executor.reconcile("personal", "a1", 1)
        self.assertEqual(recovered["state"], "succeeded")
        self.assertEqual(json.loads(recovered["result"])["event_id"], 1)
        self.assertEqual(self.provider.effects(), {"events": 1, "invitations": 1})

    def test_same_key_retry_without_lookup_deduplicates(self):
        self.provider.lookup_enabled = False
        self.provider.faults = ["after"]
        self.executor.execute("personal", "a1")
        self.executor.reconcile("personal", "a1", 1)
        self.assertEqual(self.provider.effects()["events"], 1)
        self.assertEqual(self.provider.calls, 2)

    def test_provider_rejects_changed_payload_for_same_key(self):
        self.provider.create(sample_event(), "key", 0)
        changed = sample_event() | {"title": "Different"}
        with self.assertRaises(Conflict):
            self.provider.create(changed, "key", 1)

    def test_changed_payload_rejected_before_effect(self):
        with self.assertRaises(Conflict):
            self.accept(payload=sample_event() | {"send_updates": "none"})
        self.assertEqual(self.provider.calls, 0)

    def test_new_action_id_cannot_bypass_same_workflow_step(self):
        with self.assertRaises(Conflict):
            self.accept(action="fresh-model-id")

    def test_identical_payload_explicit_new_step_is_legitimate(self):
        self.accept(action="a2", step="request-2/calendar")
        self.executor.execute("personal", "a1")
        self.executor.execute("personal", "a2")
        self.assertEqual(self.provider.effects()["events"], 2)

    def test_tenants_do_not_share_action_keys(self):
        other = self.accept(tenant="other")
        self.assertNotEqual(other["provider_key"], self.ledger.get("personal", "a1")["provider_key"])

    def test_concurrent_workers_only_claim_once(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda _: Executor(Ledger(self.root / "ledger.sqlite"), self.provider)
                          .execute("personal", "a1"), range(16)))
        self.assertEqual(self.provider.calls, 1)
        self.assertEqual(self.provider.effects()["events"], 1)

    def test_restart_after_remote_commit(self):
        with self.assertRaises(ProcessCrash):
            self.executor.execute("personal", "a1", crash_after=True)
        restarted = Ledger(self.root / "ledger.sqlite")
        self.assertEqual(restarted.recover_expired(11), 1)
        self.assertEqual(Executor(restarted, self.provider).reconcile("personal", "a1", 11)["state"],
                         "succeeded")
        self.assertEqual(self.provider.effects()["events"], 1)

    def test_stale_worker_cannot_record_success(self):
        claim = self.ledger.claim("personal", "a1", "prepared", "executing", 0)
        self.ledger.recover_expired(11)
        self.assertFalse(self.ledger.finish(claim, "succeeded", 12, "late response", {"event_id": 1}))

    def test_no_evidence_requires_review_without_second_write(self):
        self.provider.keyed = self.provider.lookup_enabled = False
        self.provider.faults = ["after"]
        self.executor.execute("personal", "a1")
        self.assertEqual(self.executor.reconcile("personal", "a1", 1, final=True)["state"], "needs_review")
        self.assertEqual(self.provider.calls, 1)

    def test_expired_key_is_not_retried(self):
        self.provider.lookup_enabled = False
        self.provider.faults = ["after"]
        self.executor.execute("personal", "a1")
        self.assertEqual(self.executor.reconcile("personal", "a1", 100, final=True)["state"], "needs_review")
        self.assertEqual(self.provider.calls, 1)

    def test_expired_approval_blocks_new_write(self):
        self.assertEqual(self.executor.execute("personal", "a1", 1000)["state"], "needs_review")
        self.assertEqual(self.provider.calls, 0)

    def test_lookup_can_confirm_existing_effect_after_approval_expires(self):
        self.provider.faults = ["after"]
        self.executor.execute("personal", "a1")
        self.assertEqual(self.executor.reconcile("personal", "a1", 1001)["state"], "succeeded")
        self.assertEqual(self.provider.calls, 1)

    def test_eventually_visible_reference_does_not_trigger_duplicate(self):
        self.provider.keyed = False
        self.provider.visibility_delay = 5
        self.provider.faults = ["after"]
        self.executor.execute("personal", "a1")
        self.assertEqual(self.executor.reconcile("personal", "a1", 1)["state"], "unknown")
        self.assertEqual(self.executor.reconcile("personal", "a1", 6)["state"], "succeeded")
        self.assertEqual(self.provider.calls, 1)

    def test_definitive_rejection_is_not_uncertainty(self):
        self.provider.faults = ["reject"]
        self.assertEqual(self.executor.execute("personal", "a1")["state"], "rejected")
        self.assertEqual(self.provider.effects()["events"], 0)

    def test_invalid_times_are_not_accepted(self):
        with self.assertRaises(ValueError):
            self.accept(action="a2", step="request-2", payload=sample_event() | {"end": "2020-01-01"})

    def test_benchmark_safety_and_honest_completion(self):
        rows = run(2)["summary"]
        durable = next(r for r in rows if r["mode"] == "durable" and r["scenario"] == "ALL")
        naive = next(r for r in rows if r["mode"] == "naive" and r["scenario"] == "ALL")
        self.assertEqual(durable["duplicate_effect_rate"], 0)
        self.assertGreater(naive["duplicate_effect_rate"], 0)
        self.assertLess(durable["confirmed_completion_rate"], durable["effect_completion_rate"])
        self.assertEqual(durable["false_success_rate"], 0)


if __name__ == "__main__":
    unittest.main()
