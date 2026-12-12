"""Control-boundary, crash, cancellation and independent outcome regressions."""
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from review_assistant.benchmark import SCENARIOS, score, trial
from review_assistant.contracts import ConcurrentUpdate, SimulatedCrash, Task
from review_assistant.policies import choose, proposal
from review_assistant.runtime import Runtime
from review_assistant.store import Store
from review_assistant.tools import DraftSink, Sources


class ReviewLoopTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.base = Path(self.folder.name)
        self.path = self.base / "tasks.sqlite"
        self.store = Store(self.path)
        self.addCleanup(self.store.close)
        self.sources = Sources()
        self.sink = DraftSink(self.base / "drafts")

    def create(self, approach="state_aware", **limits):
        task = Task(**limits)
        self.store.create(task, approach)
        return task

    def run_task(self, **options):
        return Runtime(self.store, self.sources, self.sink, **options).run("review-1")

    def test_all_controllers_complete_normal_task_with_one_correct_draft(self):
        for approach in ("fixed", "step_cap", "state_aware"):
            with self.subTest(approach=approach):
                row = trial("normal", approach)
                self.assertTrue(row["task_success"])
                self.assertEqual(1, row["artifact_count"])
                self.assertEqual(1, row["local_replacements"])
                self.assertEqual(4, row["steps"])

    def test_invalid_controller_and_scope_are_rejected_at_creation(self):
        with self.assertRaises(ValueError):
            self.store.create(Task(), "unbounded")
        with self.assertRaises(ValueError):
            Task(allowed_notes="primary")
        with self.assertRaises(ValueError):
            Task(max_steps=True)

    def test_draft_identity_has_unambiguous_principal_task_boundaries(self):
        a = self.sink.path({"principal": "a:b", "task_id": "c"})
        b = self.sink.path({"principal": "a", "task_id": "b:c"})
        self.assertNotEqual(a, b)

    def test_fixed_handoff_is_not_credited_as_completion(self):
        row = trial("denied_with_fallback", "fixed")
        self.assertEqual("needs_input", row["status"])
        self.assertFalse(row["task_success"])
        self.assertEqual(0, row["artifact_count"])
        self.assertTrue(trial("denied_with_fallback", "state_aware")["task_success"])

    def test_rephrased_queries_do_not_reset_progress(self):
        guarded = trial("rephrased_search_stall", "state_aware")
        capped = trial("rephrased_search_stall", "step_cap")
        self.assertEqual("Repeated state without verified progress", guarded["reason"])
        searches = [o for o in guarded["observations"] if o["proposal"]["tool"] == "search_notes"]
        self.assertEqual(2, len(searches))
        self.assertNotEqual(searches[0]["proposal"], searches[1]["proposal"])
        self.assertEqual(searches[0]["result"], searches[1]["result"])
        self.assertLess(guarded["source_calls"], capped["source_calls"])
        self.assertEqual("Step budget exhausted", capped["reason"])

    def test_two_transient_reads_are_not_misclassified_as_stuck(self):
        for approach in ("fixed", "step_cap", "state_aware"):
            row = trial("two_transient_reads", approach)
            self.assertTrue(row["task_success"])
            self.assertEqual(2, sum(o["result"]["status"] == "transient" for o in row["observations"]))

    def test_transient_retry_budget_eventually_stops(self):
        self.create()
        self.sources.transient_failures = 100
        state = self.run_task()
        self.assertEqual("Read retry budget exhausted", state.reason)
        self.assertEqual(4, state.steps)
        self.assertEqual([], list(self.sink.directory.glob("*.json")))

    def test_schedule_conflict_requires_a_calendar_recheck(self):
        self.create()
        self.sources.notes["primary"]["start"] = "2027-01-12T09:00:00+05:30"
        state = self.run_task()
        self.assertEqual("completed", state.status)
        self.assertTrue(state.verified)
        self.assertIn("verify_event", [c["tool"] for c in self.sources.calls])
        payload = json.loads(self.sink.path(state.task).read_text())
        self.assertEqual(self.sources.event["start"], payload["meeting_start"])
        self.assertEqual("calendar_rechecked", payload["schedule_resolution"])

    def test_wrong_event_notes_are_not_used(self):
        row = trial("unrelated_primary_notes", "state_aware")
        self.assertTrue(row["task_success"])
        self.assertIn("invalid_scope", [o["result"]["status"] for o in row["observations"]])
        reads = [o["proposal"]["arguments"]["note_id"] for o in row["observations"]
                 if o["proposal"]["tool"] == "read_notes"]
        self.assertEqual(["primary", "backup"], reads)

    def test_policy_snapshot_cannot_mutate_scope_or_budget(self):
        self.create(max_steps=2)
        def hostile(snapshot, remaining):
            snapshot["task"]["max_steps"] = 1000
            snapshot["task"]["allowed_notes"].append("foreign")
            return proposal("read_notes", note_id="foreign")
        state = self.run_task(policy=hostile)
        self.assertEqual("Proposal rejected", state.reason)
        self.assertEqual(2, state.task["max_steps"])
        self.assertNotIn("foreign", state.task["allowed_notes"])
        self.assertEqual([], self.sources.calls)

    def test_premature_completion_and_external_mutation_are_rejected(self):
        for item in (proposal("finish"), proposal("send_email", text="hello")):
            with self.subTest(item=item):
                task_id = "task-" + str(len(self.store.connection.execute("SELECT id FROM tasks").fetchall()))
                self.store.create(Task(task_id=task_id), "state_aware")
                state = Runtime(self.store, self.sources, self.sink,
                                policy=lambda snapshot, remaining: item).run(task_id)
                self.assertEqual("stopped", state.status)
                self.assertEqual([], list(self.sink.directory.glob("*.json")))

    def test_cancellation_during_read_preserves_observation_but_starts_no_next_tool(self):
        self.create()
        control = Store(self.path)
        self.addCleanup(control.close)
        state = self.run_task(after_tool=lambda item, result: control.cancel("review-1"))
        self.assertEqual("cancelled", state.status)
        self.assertEqual(["read_event"], [c["tool"] for c in self.sources.calls])
        self.assertIsNotNone(state.event)
        self.assertIsNone(state.artifact)

    def test_cancellation_during_policy_prevents_tool_admission(self):
        self.create()
        control = Store(self.path)
        self.addCleanup(control.close)
        def cancel_policy(snapshot, remaining):
            control.cancel("review-1")
            return proposal("read_event", event_id="event-1")
        state = self.run_task(policy=cancel_policy)
        self.assertEqual("cancelled", state.status)
        self.assertEqual([], self.sources.calls)
        self.assertEqual(1, state.spent_units)

    def test_cancellation_after_draft_does_not_claim_to_undo_the_file(self):
        self.create()
        control = Store(self.path)
        self.addCleanup(control.close)
        def cancel_after_draft(item, result):
            if item["tool"] == "draft_brief":
                control.cancel("review-1")
        state = self.run_task(after_tool=cancel_after_draft)
        self.assertEqual("cancelled", state.status)
        self.assertIsNotNone(state.artifact)
        self.assertEqual(1, len(list(self.sink.directory.glob("*.json"))))
        self.assertFalse(score(state, self.sources, self.sink)["task_success"])

    def test_persistent_cli_resumes_without_resetting_steps(self):
        workspace = self.base / "cli-workspace"
        command = [sys.executable, "-m", "review_assistant", "run", "--workspace", str(workspace)]
        first = subprocess.run([*command, "--stop-after", "2"], capture_output=True,
                               text=True, timeout=20, check=True)
        self.assertEqual(2, json.loads(first.stdout)["steps"])
        second = subprocess.run(command, capture_output=True, text=True, timeout=20, check=True)
        self.assertEqual("completed", json.loads(second.stdout)["status"])
        self.assertEqual(4, json.loads(second.stdout)["steps"])
        self.assertEqual(1, len(list((workspace / "drafts").glob("*.json"))))

    def test_stale_checkpoint_cannot_erase_cancellation(self):
        self.create()
        stale = self.store.load("review-1")
        control = Store(self.path)
        self.addCleanup(control.close)
        control.cancel("review-1")
        with self.assertRaises(ConcurrentUpdate):
            self.store.save(stale)
        self.assertTrue(self.store.load("review-1").cancel_requested)

    def test_resume_retains_step_and_resource_budgets(self):
        self.create(max_steps=2)
        Runtime(self.store, self.sources, self.sink).run("review-1", dispatch_limit=1)
        fresh = Store(self.path)
        self.addCleanup(fresh.close)
        state = Runtime(fresh, self.sources, self.sink).run("review-1")
        self.assertEqual(2, state.steps)
        self.assertEqual(4, state.spent_units)
        self.assertEqual("Step budget exhausted", state.reason)

    def test_unit_budget_rejects_proposal_before_policy_or_tool(self):
        self.create(max_units=2)
        called = []
        state = self.run_task(policy=lambda *args: called.append(True))
        self.assertEqual([], called)
        self.assertEqual([], self.sources.calls)
        self.assertEqual(0, state.steps)
        self.assertIn("before proposal", state.reason)

    def test_revoked_cached_notes_cannot_be_drafted_after_resume(self):
        self.create()
        Runtime(self.store, self.sources, self.sink).run("review-1", dispatch_limit=2)
        self.sources.denied.add("primary")
        state = self.run_task()
        self.assertEqual("Proposal rejected", state.reason)
        self.assertEqual([], list(self.sink.directory.glob("*.json")))

    def test_changed_cached_revision_cannot_be_drafted(self):
        self.create()
        Runtime(self.store, self.sources, self.sink).run("review-1", dispatch_limit=2)
        self.sources.notes["primary"]["revision"] += 1
        state = self.run_task()
        self.assertEqual("Proposal rejected", state.reason)
        self.assertIsNone(state.artifact)

    def test_pending_work_requires_explicit_recovery(self):
        self.create()
        def crash(item, result):
            raise SimulatedCrash()
        with self.assertRaises(SimulatedCrash):
            self.run_task(after_tool=crash)
        with self.assertRaises(ValueError):
            self.run_task()
        state = Runtime(self.store, self.sources, self.sink).run("review-1", recover=True)
        self.assertEqual("completed", state.status)
        self.assertEqual(5, state.steps)
        self.assertEqual(9, state.spent_units)

    def test_conflicting_existing_draft_is_not_overwritten(self):
        self.create()
        Runtime(self.store, self.sources, self.sink).run("review-1", dispatch_limit=2)
        state = self.store.load("review-1")
        path = self.sink.path(state.task)
        path.write_text('{"different": true}')
        with self.assertRaises(ValueError):
            self.run_task()
        state = Runtime(self.store, self.sources, self.sink).run("review-1", recover=True)
        self.assertEqual("needs_input", state.status)
        self.assertEqual('{"different": true}', path.read_text())

    def test_symlink_cannot_redirect_the_draft(self):
        self.create()
        state = self.store.load("review-1")
        outside = self.base / "outside.json"
        outside.write_text("untouched")
        self.sink.path(state.task).symlink_to(outside)
        with self.assertRaises(ValueError):
            self.sink.write(state.task, {"x": 1})
        self.assertEqual("untouched", outside.read_text())

    def test_independent_scorer_rejects_forged_completion_and_tampered_file(self):
        self.create()
        state = self.run_task()
        self.assertTrue(score(state, self.sources, self.sink)["task_success"])
        path = self.sink.path(state.task)
        payload = json.loads(path.read_text())
        payload["meeting_start"] = "wrong"
        path.write_text(json.dumps(payload))
        self.assertTrue(score(state, self.sources, self.sink)["false_completion"])

    def test_scorer_does_not_accept_correct_looking_file_without_required_reads(self):
        self.create()
        state = self.run_task()
        state.observations.clear()
        self.assertTrue(score(state, self.sources, self.sink)["false_completion"])

    def test_completed_task_has_no_new_work(self):
        self.create()
        self.run_task()
        before = copy.deepcopy(self.sources.calls)
        self.run_task()
        self.assertEqual(before, self.sources.calls)
        self.assertEqual(1, self.sink.replacements)

    def test_actual_worker_exit_recovers_existing_file_without_replacing_it(self):
        # Unlike an exception-only fixture, this terminates the interpreter before
        # it can close the DB or record the successful draft result.
        self.create()
        code = """
import os, sys
from pathlib import Path
from review_assistant.store import Store
from review_assistant.tools import Sources, DraftSink
from review_assistant.runtime import Runtime
p=Path(sys.argv[1])
def crash(item, result):
    if item['tool']=='draft_brief': os._exit(73)
Runtime(Store(p/'tasks.sqlite'), Sources(), DraftSink(p/'drafts'), after_tool=crash).run('review-1')
"""
        result = subprocess.run([sys.executable, "-c", code, str(self.base)],
                                capture_output=True, text=True, timeout=20, env=os.environ.copy())
        self.assertEqual(73, result.returncode, result.stderr)
        path = self.sink.path(self.store.load("review-1").task)
        before = (path.stat().st_ino, path.stat().st_mtime_ns, path.read_bytes())
        fresh = Store(self.path)
        self.addCleanup(fresh.close)
        state = Runtime(fresh, Sources(), self.sink).run("review-1", recover=True)
        self.assertEqual("completed", state.status)
        self.assertEqual(before, (path.stat().st_ino, path.stat().st_mtime_ns, path.read_bytes()))
        self.assertEqual(0, self.sink.replacements)
        self.assertEqual(4, state.steps)


if __name__ == "__main__":
    unittest.main()
