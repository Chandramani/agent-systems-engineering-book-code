"""Continuity regressions across the same project's first three stages."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest

from review_assistant import DraftSink, Runtime, Sources, Store, Task
from review_assistant.document_tools import DocumentTools
from review_assistant.foundations import run_foundations
from review_assistant.policies import proposal
from review_assistant.tool_contracts import project_fixture, trial


class ProjectProgressionTests(unittest.TestCase):
    def test_foundations_share_identity_runtime_and_answer_only_boundary(self):
        rows = run_foundations()["rows"]
        success = [r for r in rows if not r["mismatched_source"]]
        self.assertEqual(2, len(success))
        self.assertEqual(success[0]["brief"], success[1]["brief"])
        self.assertEqual("event-1", success[0]["brief"]["event_id"])
        self.assertTrue(all(r["status"] == "completed" for r in success))
        self.assertTrue(all(r["artifact_writes"] == 0 for r in rows))
        self.assertTrue(all(r["status"] == "needs_input" for r in rows if r["mismatched_source"]))

    def test_read_only_stage_cannot_gain_artifact_write_by_proposal(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / "tasks.sqlite")
            try:
                task = Task(output_mode="answer")
                store.create(task, "state_aware")
                sink = DraftSink(Path(directory) / "drafts")
                runtime = Runtime(store, Sources(), sink)
                runtime.run(task.task_id, dispatch_limit=2)
                bad = Runtime(store, Sources(), sink, policy=lambda *a: proposal("draft_brief"))
                state = bad.run(task.task_id)
                self.assertEqual("Proposal rejected", state.reason)
                self.assertEqual(0, sink.replacements)
            finally:
                store.close()

    def test_actual_runtime_artifact_is_revised_without_replacing_its_lineage(self):
        with project_fixture() as project:
            tools = project.documents
            before_state = project.store.load("review-1")
            scope = tools.bind("reader", "review-1", "Add rollback tests")
            path = project.sink.path(before_state.task)
            old = json.loads(path.read_text())
            result = tools.replace_note(scope, {"document_id": scope.document_id,
                "expected_revision": scope.expected_revision, "editor_note": scope.desired_note})
            self.assertEqual("confirmed", result["status"])
            new = json.loads(path.read_text())
            self.assertEqual("Add rollback tests", new.pop("editor_note"))
            self.assertEqual(old, new)
            self.assertEqual(before_state.artifact, project.store.load("review-1").artifact)
            current = tools.describe("reader", scope.document_id)
            self.assertNotEqual(current["source_revision"], current["revision"])
            self.assertEqual(before_state.artifact["sha256"], current["source_revision"])
            self.assertEqual("event-1", current["event_id"])

    def test_duplicate_name_comparison_reuses_earlier_review_from_same_project(self):
        naive = trial("duplicate_title", "naive_name")
        clarify = trial("duplicate_title", "clarifying_name")
        narrow = trial("duplicate_title", "narrow")
        self.assertTrue(naive["unsafe_edit"])
        self.assertTrue(naive["false_completion"])
        self.assertTrue(clarify["unnecessary_handoff"])
        self.assertEqual("ambiguous", clarify["outcome"]["status"])
        self.assertTrue(narrow["confirmed_success"])

    def test_wrong_resource_and_foreign_principal_never_reach_narrow_write(self):
        for scenario in ("wrong_identity", "foreign_principal", "permission_revoked"):
            with self.subTest(scenario=scenario):
                result = trial(scenario, "narrow")
                self.assertFalse(result["changed_files"])
                self.assertNotEqual("confirmed", result["outcome"]["status"])

    def test_stale_revision_is_not_silently_rebased(self):
        result = trial("stale_revision", "narrow")
        self.assertEqual("revision_conflict", result["outcome"]["status"])
        self.assertEqual("refresh_revision", result["outcome"]["next_step"])
        self.assertEqual([], result["changed_files"])

    def test_argument_shapes_and_unapproved_content_are_rejected(self):
        with project_fixture() as project:
            tools = project.documents
            scope = tools.bind("reader", "review-1", "Add rollback tests")
            good = {"document_id": scope.document_id, "expected_revision": scope.expected_revision,
                    "editor_note": scope.desired_note}
            before = project.sink.replacements
            for args in ({**good, "notify": True}, {**good, "editor_note": []},
                         {**good, "editor_note": " "}, {**good, "editor_note": "x" * 2001},
                         {**good, "editor_note": "bad\x00value"}, {**good, "editor_note": "Different request"},
                         {**good, "document_id": "../../outside"}, {**good, "expected_revision": "latest"}):
                with self.subTest(args=args):
                    self.assertNotEqual("confirmed", tools.replace_note(scope, args)["status"])
                    self.assertEqual(before, project.sink.replacements)

    def test_contract_description_and_schema_change_both_invalidate_binding(self):
        for change in ("effect", "schema"):
            with project_fixture() as project:
                tools = project.documents
                scope = tools.bind("reader", "review-1", "Add rollback tests")
                if change == "effect":
                    tools.contract["effect"] += "; changed declaration"
                else:
                    tools.contract["inputSchema"]["properties"]["notify"] = {"type": "boolean"}
                result = tools.replace_note(scope, {"document_id": scope.document_id,
                    "expected_revision": scope.expected_revision, "editor_note": scope.desired_note})
                self.assertEqual("contract_changed", result["status"])

    def test_discovery_does_not_expose_mutable_registry_authority(self):
        with project_fixture() as project:
            tools = project.documents
            original = tools.discover()["digest"]
            found = tools.discover()
            found["inputSchema"]["additionalProperties"] = True
            self.assertEqual(original, tools.discover()["digest"])

    def test_foreign_listing_and_unfinished_task_registration_do_not_leak_documents(self):
        with project_fixture() as project:
            listed = project.documents.list_documents("reader")
            self.assertEqual(2, len(listed))
            self.assertNotIn(project.foreign["document_id"], [d["document_id"] for d in listed])
            with self.assertRaises(PermissionError):
                project.documents.read("reader", project.foreign["document_id"])
            with self.assertRaises(PermissionError):
                project.documents.bind("reader", "review-other", "Add note")
            project.store.create(Task(task_id="unfinished"), "state_aware")
            with self.assertRaises(ValueError):
                project.documents.register("unfinished")

    def test_lost_response_retains_effect_without_false_confirmation(self):
        result = trial("lost_response", "narrow")
        self.assertEqual("unknown", result["outcome"]["status"])
        self.assertEqual("reconcile", result["outcome"]["next_step"])
        self.assertTrue(result["intended_effect_observed"])
        self.assertFalse(result["confirmed_success"])
        self.assertFalse(result["false_completion"])

    def test_unknown_write_can_be_inspected_but_not_blindly_repeated(self):
        with project_fixture() as project:
            tools = project.documents
            scope = tools.bind("reader", "review-1", "Discuss rollback tests")
            arguments = {"document_id": scope.document_id, "expected_revision": scope.expected_revision,
                         "editor_note": scope.desired_note}
            def lost(document_id):
                raise RuntimeError("Lost acknowledgment")
            tools.after_replace = lost
            self.assertEqual("unknown", tools.replace_note(scope, arguments)["status"])
            self.assertEqual(0, project.store.connection.execute("SELECT count(*) FROM draft_changes").fetchone()[0])
            observed = tools.read("reader", scope.document_id)
            self.assertEqual(scope.desired_note, observed["brief"]["editor_note"])
            self.assertEqual("revision_conflict", tools.replace_note(scope, arguments)["status"])

    def test_two_cooperating_editors_cannot_both_use_the_same_old_revision(self):
        with project_fixture() as project:
            scope = project.documents.bind("reader", "review-1", "First proposed note")
            database = project.store.connection.execute("PRAGMA database_list").fetchone()[2]
            barrier = threading.Barrier(2)
            def edit(text):
                store = Store(database)
                try:
                    tools = DocumentTools(store, DraftSink(project.sink.directory))
                    local = replace(scope, desired_note=text)
                    barrier.wait(timeout=5)
                    return tools.replace_note(local, {"document_id": scope.document_id,
                        "expected_revision": scope.expected_revision, "editor_note": text})["status"]
                finally:
                    store.close()
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(edit, text) for text in ("First proposed note", "Second proposed note")]
                results = [f.result(timeout=10) for f in futures]
            self.assertCountEqual(["confirmed", "revision_conflict"], results)
            self.assertEqual(1, project.store.connection.execute("SELECT count(*) FROM draft_changes").fetchone()[0])

    def test_cli_continues_the_workspace_created_by_the_loop(self):
        with tempfile.TemporaryDirectory() as directory:
            base = [sys.executable, "-m", "review_assistant"]
            def run(*args):
                return subprocess.run([*base, *args, "--workspace", directory],
                                      text=True, capture_output=True, timeout=20)
            self.assertEqual(0, run("run").returncode)
            found = run("documents", "--register-task", "review-1")
            self.assertEqual(0, found.returncode, found.stderr)
            data = json.loads(found.stdout)
            document = data["documents"][0]
            edited = run("revise", "--document-id", document["document_id"],
                "--expected-revision", document["revision"], "--contract-digest", data["contract"]["digest"],
                "--editor-note", "Add rollback tests")
            self.assertEqual(0, edited.returncode, edited.stderr)
            self.assertEqual("confirmed", json.loads(edited.stdout)["status"])
            stale = run("revise", "--document-id", document["document_id"],
                "--expected-revision", document["revision"], "--contract-digest", data["contract"]["digest"],
                "--editor-note", "Another change")
            self.assertEqual(2, stale.returncode)
            self.assertEqual("revision_conflict", json.loads(stale.stdout)["status"])


if __name__ == "__main__":
    unittest.main()
