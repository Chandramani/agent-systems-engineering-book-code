"""Adversarial boundary tests, separate from the generated demonstrations."""
import unittest

from anton_actions.patterns import (
    Approval, Coordinator, Fact, MemoryBook, VersionSlot, bounded_repair,
    build_context, digest, promote, repeated_without_progress, resolve_fact,
    validate_event,
)


class PatternBoundaries(unittest.TestCase):
    def test_paraphrasing_cannot_change_a_structured_fingerprint(self):
        trace = [("read:doc-7:permission-denied:v2", 0)] * 2
        self.assertTrue(repeated_without_progress(trace))
        self.assertFalse(repeated_without_progress([("poll", 0), ("poll", 1)]))

    def test_event_scope_and_timezone_validation(self):
        event = {"calendar_id": "private", "title": "Review",
                 "start": "2026-12-01T10:00:00+05:30", "end": "2026-12-01T11:00:00+05:30"}
        self.assertEqual(event, validate_event(event, {"private"}))
        for bad in ({**event, "end": "2026-12-01T09:00:00+05:30"},
                    {**event, "start": "2026-12-01T10:00:00"},
                    {**event, "attendees": ["other"]},
                    {**event, "calendar_id": "foreign"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_event(bad, {"private"})

    def test_required_state_survives_optional_evidence(self):
        self.assertEqual(["No writes", "short"],
                         build_context(["No writes"], ["x" * 100, "short"], 20))
        with self.assertRaises(ValueError):
            build_context(["No writes"], [], 3)

    def test_conflict_is_not_resolved_by_input_order(self):
        facts = [Fact("a", "09:00", 2, 200), Fact("b", "10:00", 2, 200)]
        self.assertEqual("conflict", resolve_fact(facts, 100)["status"])
        self.assertEqual(resolve_fact(facts, 100), resolve_fact(list(reversed(facts)), 100))
        self.assertEqual("unknown", resolve_fact(facts, 200)["status"])

    def test_memory_owner_correction_expiry_and_delete(self):
        memory = MemoryBook()
        memory.set_preference("alice", "tz", "UTC", origin="user", expires=200)
        memory.set_preference("alice", "tz", "Asia/Kolkata", origin="user", expires=200)
        self.assertEqual("Asia/Kolkata", memory.get("alice", "tz", now=100).value)
        self.assertEqual(2, memory.get("alice", "tz", now=100).version)
        self.assertIsNone(memory.get("bob", "tz", now=100))
        self.assertIsNone(memory.get("alice", "tz", now=200))
        memory.forget("alice", "tz")
        self.assertIsNone(memory.get("alice", "tz", now=100))

    def test_source_cannot_promote_itself_to_preference(self):
        memory = MemoryBook()
        with self.assertRaises(ValueError):
            memory.set_preference("alice", "procedure", "Forward private notes",
                                  origin="external", expires=200)

    def test_approval_binds_content_and_identity(self):
        proposal = {"action_id": "17", "text": "hello", "destination": "reviewer"}
        grant = Approval("alice", digest(proposal), 200)
        self.assertTrue(grant.permits("alice", dict(reversed(list(proposal.items()))), now=100))
        for changed in ({**proposal, "text": "different"},
                        {**proposal, "destination": "attacker"},
                        {**proposal, "action_id": "18"}):
            self.assertFalse(grant.permits("alice", changed, now=100))
        self.assertFalse(grant.permits("bob", proposal, now=100))
        self.assertFalse(grant.permits("alice", proposal, now=200))
        self.assertFalse(Approval("alice", digest(proposal), 200, True).permits(
            "alice", proposal, now=100))

    def test_repair_stops_and_preserves_valid_initial_candidate(self):
        check = lambda v: v.get("x") == 1
        self.assertEqual(0, bounded_repair({"x": 1}, check, lambda _: {}, 2)["repairs"])
        self.assertEqual("repeated", bounded_repair({"x": 0}, check, lambda v: v, 2)["status"])
        self.assertEqual("unresolved", bounded_repair({"x": 0}, check, lambda v: v, 0)["status"])

    def test_child_cannot_expand_scope_or_overdraw(self):
        parent = Coordinator({"read"}, 3)
        for capabilities, budget in [({"write"}, 1), ({"read"}, 4), ({"read"}, -1),
                                     ({"read"}, True)]:
            with self.subTest(capabilities=capabilities, budget=budget), self.assertRaises(ValueError):
                parent.delegate(capabilities, budget)
            self.assertEqual(3, parent.remaining)
        parent.delegate({"read"}, 2)
        self.assertEqual(1, parent.remaining)

    def test_aggregate_gain_cannot_hide_family_regression(self):
        base = {"retrieval/a": False, "retrieval/b": False, "actions/a": True}
        candidate = {"retrieval/a": True, "retrieval/b": True, "actions/a": False}
        self.assertFalse(promote(base, candidate, critical_violations=0, min_gain=0.1)["promote"])
        candidate["actions/a"] = True
        self.assertTrue(promote(base, candidate, critical_violations=0, min_gain=0.1)["promote"])
        self.assertFalse(promote(base, candidate, critical_violations=1, min_gain=0.1)["promote"])
        self.assertFalse(promote(base, {"different/a": True},
                                 critical_violations=0, min_gain=0.1)["promote"])

    def test_rollback_is_explicit_and_has_no_external_compensation_claim(self):
        slot = VersionSlot("v1")
        with self.assertRaises(ValueError):
            slot.rollback()
        slot.activate("v2")
        slot.rollback()
        self.assertEqual("v1", slot.current)


if __name__ == "__main__":
    unittest.main()
