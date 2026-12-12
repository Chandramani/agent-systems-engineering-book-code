"""Completion is a checked outcome; output shape, confidence and permission differ."""
import asyncio
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from review_assistant import DraftSink, Runtime, Sources, Store, Task
from review_assistant.completion import Acceptance, accept_candidate, bounded_call, submission_proposal
from review_assistant.policies import choose, proposal


class CompletionTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "tasks.sqlite"
        self.store = Store(self.path)
        self.addCleanup(self.store.close)
        self.sources = Sources()
        self.sink = DraftSink(Path(self.folder.name) / "drafts")
        self.now = 10

    def runtime(self, **kwargs):
        return Runtime(self.store, self.sources, self.sink, clock=lambda: self.now, **kwargs)

    def create(self, **kwargs):
        self.store.create(Task(**kwargs), "state_aware")

    def test_explicit_and_structured_finish_after_four_steps(self):
        for mode in ("explicit", "structured"):
            with self.subTest(mode=mode):
                self.store.create(Task(task_id=mode, completion_mode=mode), "state_aware")
                state = self.runtime().run(mode)
                self.assertEqual("completed", state.status)
                self.assertEqual(4, state.steps)
                self.assertEqual("submit_brief" if mode == "structured" else "finish",
                                 state.observations[-1]["proposal"]["tool"])

    def test_goal_and_terminal_tool_skip_extra_finish_but_still_check_artifact(self):
        for mode in ("goal", "terminal_tool"):
            with self.subTest(mode=mode):
                self.store.create(Task(task_id=mode, completion_mode=mode), "state_aware")
                state = self.runtime().run(mode, dispatch_limit=2)
                self.assertEqual("ready", state.status)  # Two successful reads are not the goal.
                state = self.runtime().run(mode)
                self.assertEqual("completed", state.status)
                self.assertEqual(3, state.steps)
                self.assertEqual("draft_brief", state.observations[-1]["proposal"]["tool"])

    def test_plain_text_is_not_completion(self):
        self.create()
        state = self.runtime(policy=lambda *args: "I am done").run("review-1")
        self.assertEqual("stopped", state.status)
        self.assertIsNone(state.artifact)

    def test_goal_does_not_accept_file_existence_alone(self):
        self.create(completion_mode="goal")
        def tamper(item, result):
            if item["tool"] == "draft_brief":
                self.sink.path(self.store.load("review-1").task).write_text('{"wrong": true}')
        state = self.runtime(after_tool=tamper).run("review-1")
        self.assertNotEqual("completed", state.status)

    def test_terminal_tool_success_does_not_override_revocation(self):
        self.create(completion_mode="terminal_tool")
        def revoke(item, result):
            if item["tool"] == "draft_brief":
                self.sources.denied.add("primary")
        state = self.runtime(after_tool=revoke).run("review-1")
        self.assertEqual("needs_input", state.status)
        self.assertEqual(1, self.sink.replacements)

    def test_schema_error_becomes_feedback_then_corrected_submission_succeeds(self):
        self.create(completion_mode="structured")
        def policy(state, remaining):
            if state["artifact"] and not any(o["result"]["status"] == "invalid_output"
                                             for o in state["observations"]):
                return submission_proposal("not JSON")
            return choose(state, remaining)
        state = self.runtime(policy=policy).run("review-1")
        self.assertEqual("completed", state.status)
        self.assertEqual(5, state.steps)
        feedback = [o for o in state.observations if o["result"]["status"] == "invalid_output"]
        self.assertEqual(1, len(feedback))
        self.assertIn("Supply exactly", feedback[0]["result"]["feedback"])
        self.assertEqual(1, self.sink.replacements)

    def test_schema_valid_but_wrong_task_does_not_complete(self):
        self.create(completion_mode="structured", max_steps=4)
        def wrong(state, remaining):
            if state["artifact"]:
                return submission_proposal(json.dumps({"event_id": "another-event", "notes_id": "primary",
                                                       "draft_sha256": state["artifact"]["sha256"]}))
            return choose(state, remaining)
        state = self.runtime(policy=wrong).run("review-1")
        self.assertEqual("stopped", state.status)
        self.assertIn("does not match", state.observations[-1]["result"]["feedback"])

    def test_structured_mode_cannot_bypass_its_schema_with_finish(self):
        self.create(completion_mode="structured")
        def bypass(state, remaining):
            return proposal("finish") if state["artifact"] else choose(state, remaining)
        self.assertEqual("Proposal rejected", self.runtime(policy=bypass).run("review-1").reason)

    def test_duplicate_oversized_and_nonfinite_json_are_rejected(self):
        for value in ('{"event_id":"a","event_id":"b"}', '{"x":NaN}', "x" * 8193, "[", None):
            self.assertIsNone(submission_proposal(value)["arguments"])

    def test_review_pauses_and_acceptance_rechecks_without_another_write(self):
        self.create(require_review=True, max_steps=4)
        state = self.runtime().run("review-1")
        self.assertEqual("awaiting_review", state.status)
        before = state.steps
        self.assertEqual("awaiting_review", self.runtime().run("review-1").status)
        self.store.review("review-1", principal="reader", draft_sha256=state.artifact["sha256"], approved=True)
        fresh = Store(self.path)
        self.addCleanup(fresh.close)
        state = Runtime(fresh, self.sources, self.sink, clock=lambda: self.now).run("review-1")
        self.assertEqual("completed", state.status)
        self.assertEqual(before, state.steps)
        self.assertEqual(1, self.sink.replacements)

    def test_review_cannot_change_identity_or_replay_a_decision(self):
        self.create(require_review=True)
        state = self.runtime().run("review-1")
        for principal, digest in (("other", state.artifact["sha256"]), ("reader", "wrong")):
            with self.assertRaises(ValueError):
                self.store.review("review-1", principal=principal, draft_sha256=digest, approved=True)
        self.store.review("review-1", principal="reader", draft_sha256=state.artifact["sha256"], approved=True)
        with self.assertRaises(ValueError):
            self.store.review("review-1", principal="reader", draft_sha256=state.artifact["sha256"], approved=True)

    def test_review_approval_is_not_proof_if_artifact_or_access_changes(self):
        self.create(require_review=True)
        state = self.runtime().run("review-1")
        self.store.review("review-1", principal="reader", draft_sha256=state.artifact["sha256"], approved=True)
        self.sources.denied.add("primary")
        self.assertEqual("needs_input", self.runtime().run("review-1").status)

    def test_review_rejects_changed_file_after_decision(self):
        self.create(require_review=True)
        state = self.runtime().run("review-1")
        self.store.review("review-1", principal="reader", draft_sha256=state.artifact["sha256"], approved=True)
        self.sink.path(state.task).write_text("changed after review")
        self.assertEqual("needs_input", self.runtime().run("review-1").status)

    def test_policy_cannot_disable_the_review_requirement(self):
        self.create(require_review=True)
        def policy(snapshot, remaining):
            snapshot["task"]["require_review"] = False
            return choose(snapshot, remaining)
        self.assertEqual("awaiting_review", self.runtime(policy=policy).run("review-1").status)

    def test_review_rejection_and_cancellation_never_complete(self):
        self.create(require_review=True)
        state = self.runtime().run("review-1")
        self.store.review("review-1", principal="reader", draft_sha256=state.artifact["sha256"], approved=False)
        self.assertEqual("needs_input", self.runtime().run("review-1").status)

    def test_cancelled_review_cannot_be_approved(self):
        self.create(require_review=True)
        state = self.runtime().run("review-1")
        self.store.cancel("review-1")
        with self.assertRaises(ValueError):
            self.store.review("review-1", principal="reader", draft_sha256=state.artifact["sha256"], approved=True)
        self.assertEqual("cancelled", self.runtime().run("review-1").status)

    def test_deadline_before_policy_invocation(self):
        self.create(deadline=10)
        calls = []
        state = self.runtime(policy=lambda *args: calls.append(True)).run("review-1")
        self.assertEqual([], calls)
        self.assertEqual(0, state.steps)
        self.assertEqual("stopped", state.status)

    def test_deadline_during_policy_prevents_tool_dispatch(self):
        self.create(deadline=11)
        def late(state, remaining):
            self.now = 12
            return choose(state, remaining)
        state = self.runtime(policy=late).run("review-1")
        self.assertEqual([], self.sources.calls)
        self.assertEqual("Deadline exceeded before tool admission", state.reason)

    def test_late_tool_result_retains_its_effect_but_does_not_claim_timely_success(self):
        self.create(deadline=11, completion_mode="goal")
        def late(item, result):
            if item["tool"] == "draft_brief":
                self.now = 12
        state = self.runtime(after_tool=late).run("review-1")
        self.assertEqual("stopped", state.status)
        self.assertIsNotNone(state.artifact)
        self.assertEqual(1, self.sink.replacements)

    def test_resume_does_not_reset_deadline_or_override_it_with_approval(self):
        self.create(deadline=11, require_review=True)
        state = self.runtime().run("review-1")
        self.store.review("review-1", principal="reader", draft_sha256=state.artifact["sha256"], approved=True)
        self.now = 12
        self.assertEqual("stopped", self.runtime().run("review-1").status)

    def test_expired_recovery_cannot_create_a_missing_draft(self):
        self.create(deadline=11)
        runtime = self.runtime()
        state = runtime.run("review-1", dispatch_limit=2)
        state.steps += 1
        state.spent_units += 3
        state.pending = {"phase": "tool", "proposal": proposal("draft_brief"),
                         "payload": runtime._payload(state), "step": state.steps}
        state.status = "running"
        self.store.save(state)
        self.now = 12
        result = self.runtime().run("review-1", recover=True)
        self.assertEqual("stopped", result.status)
        self.assertEqual(0, self.sink.replacements)
        self.assertEqual([], list(self.sink.directory.glob("*.json")))

    def test_invalid_completion_contracts_fail_before_task_creation(self):
        for config in ({"deadline": float("nan")}, {"deadline": True}, {"max_errors": 0},
                       {"max_errors": True}, {"require_review": "yes"}, {"completion_mode": []}):
            with self.subTest(config=config), self.assertRaises(ValueError):
                Task(**config)

    def test_cli_review_and_resume_do_not_reset_deadline_or_spend_another_step(self):
        workspace = Path(self.folder.name) / "cli-review"
        run = [sys.executable, "-m", "review_assistant", "run", "--workspace", str(workspace)]
        def invoke(command):
            return subprocess.run(command, capture_output=True, text=True, timeout=20)
        first = invoke([*run, "--completion-mode", "goal", "--require-review", "--max-steps", "3",
                        "--max-errors", "2", "--timeout-seconds", "3600"])
        self.assertEqual(0, first.returncode, first.stderr)
        waiting = json.loads(first.stdout)
        self.assertEqual("awaiting_review", waiting["status"])
        reset = invoke([*run, "--timeout-seconds", "3600"])
        self.assertEqual(2, reset.returncode)
        approve = invoke([sys.executable, "-m", "review_assistant", "review", "--workspace", str(workspace),
                          "--principal", "reader", "--draft-sha256", waiting["artifact"]["sha256"], "--approve"])
        self.assertEqual(0, approve.returncode, approve.stderr)
        resumed = invoke(run)
        self.assertEqual(0, resumed.returncode, resumed.stderr)
        final = json.loads(resumed.stdout)
        self.assertEqual("completed", final["status"])
        self.assertEqual(3, final["steps"])

    def test_error_streak_survives_checkpoint_and_success_resets_it(self):
        self.create(max_errors=2)
        self.sources.transient_failures = 3
        self.runtime().run("review-1", dispatch_limit=2)
        self.assertEqual(1, self.store.load("review-1").error_streak)
        state = self.runtime().run("review-1")
        self.assertEqual("Consecutive returned-error limit reached", state.reason)
        self.assertEqual(2, state.error_streak)

    def test_successful_search_resets_error_streak(self):
        self.create(max_errors=2)
        self.sources.denied.add("primary")
        state = self.runtime().run("review-1")
        self.assertEqual("completed", state.status)
        self.assertEqual(0, state.error_streak)

    def test_self_check_cannot_override_independent_failure(self):
        result = accept_candidate({"time": "wrong"},
            lambda candidate: Acceptance(candidate["time"] == "10:00", "Check fixture time"),
            self_check=lambda candidate: True)
        self.assertFalse(result.accepted)

    def test_judge_contract_and_mutable_snapshot_fail_closed(self):
        candidate = {"time": "10:00"}
        def mutate(value):
            value["time"] = "wrong"
            return True
        result = accept_candidate(candidate, lambda value: Acceptance(True, "Fixture checked"),
                                  self_check=mutate)
        self.assertTrue(result.accepted)
        self.assertEqual({"time": "10:00"}, candidate)
        with self.assertRaises(ValueError):
            accept_candidate(candidate, lambda value: "yes")
        with self.assertRaises(ValueError):
            Acceptance("yes", "No typed decision")

    def test_existing_checkpoint_without_new_fields_uses_old_explicit_behavior(self):
        self.create()
        state = self.store.load("review-1")
        for key in ("completion_mode", "require_review", "deadline", "max_errors"):
            state.task.pop(key)
        data = state.record()
        for key in ("error_streak", "review_request", "review_decision"):
            data.pop(key)
        with self.store.connection:
            self.store.connection.execute("UPDATE tasks SET state=? WHERE id=?", (json.dumps(data), "review-1"))
        self.assertEqual("completed", self.runtime().run("review-1").status)


class CallDeadlineTests(unittest.IsolatedAsyncioTestCase):
    async def test_completed_call_and_cooperative_timeout(self):
        async def immediate():
            return "known result"
        self.assertEqual("returned", (await bounded_call(immediate, 1))["status"])
        cleaned = []
        async def blocked():
            try:
                await asyncio.Event().wait()
            finally:
                cleaned.append(True)
        result = await bounded_call(blocked, 0.01)
        self.assertEqual({"status": "timed_out", "outcome": "unknown"}, result)
        self.assertEqual([True], cleaned)

    async def test_external_cancellation_is_not_success_or_a_timeout_result(self):
        async def cancelled():
            raise asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await bounded_call(cancelled, 1)

    async def test_invalid_timeout_does_not_start_call(self):
        called = []
        async def call():
            called.append(True)
        with self.assertRaises(ValueError):
            await bounded_call(call, float("nan"))
        self.assertEqual([], called)
