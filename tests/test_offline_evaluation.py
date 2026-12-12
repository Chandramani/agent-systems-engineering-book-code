"""Runner/scorer regression tests. Synthetic fixtures only; no model studies."""
import json
from pathlib import Path
import shutil
import socket
import tempfile
import unittest
from unittest.mock import patch

from review_assistant.offline_evaluation import run_offline, inspect_run, render_summary
from review_assistant.offline_scoring import score_trial, seal_observation


class OfflineRunnerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.directory = Path(cls.temp.name) / 'run'
        with patch.object(socket.socket, 'connect', side_effect=AssertionError('No network permitted')):
            cls.report = run_offline(cls.directory)
        cls.plan = json.loads((cls.directory / 'plan.json').read_text())

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def load_case(self, case_id):
        directory = self.directory / 'cases' / case_id
        return [json.loads((directory / name).read_text()) for name in
                ('before.json', 'after.json', 'observation.json')]

    def test_all_cases_execute_real_adapters_in_separate_workspaces(self):
        self.assertEqual(self.report['counts'], {'pass': 8, 'fail': 0, 'unknown': 0, 'invalid': 0, 'not_run': 0})
        self.assertEqual(self.report['resources']['model_calls'], 0)
        self.assertEqual(self.report['resources']['model_api_usd'], 0)
        self.assertIsNone(self.report['resources']['host_compute_usd'])
        self.assertEqual(self.report['development_findings'], [])
        self.assertFalse(self.report['comparison_eligible'])
        self.assertFalse(self.report['promote'])
        self.assertEqual(self.report['learning_candidate'], 'inactive')
        databases = list((self.directory / 'workspaces').rglob('checkpoints.sqlite'))
        self.assertEqual(len(databases), 8)
        self.assertEqual(len({p.resolve() for p in databases}), 8)
        for p in databases:
            self.assertGreater(p.stat().st_size, 0)

    def test_three_actual_process_crashes_have_distinct_committed_states(self):
        a, b, obs = self.load_case('dev/read-recovery')
        primary = self.plan['targets']['primary']
        self.assertEqual(obs['setup_fault_exit'], 74)
        self.assertEqual(a['facts']['readers']['jobs'][primary]['state'], 'interrupted')
        self.assertEqual(b['facts']['readers']['jobs'][primary]['attempts'], 2)
        a, b, obs = self.load_case('heldout/receipt-reuse')
        self.assertEqual(obs['setup_fault_exit'], 75)
        self.assertEqual(obs['operation_counts']['source_calls'], 0)
        self.assertTrue(obs['return']['reused'])
        a, b, obs = self.load_case('heldout/unknown-action')
        action = self.plan['targets']['action']
        self.assertEqual(obs['operation_fault_exit'], 73)
        self.assertEqual(b['facts']['actions'][action]['state'], 'executing')
        self.assertEqual(b['facts']['provider'][action]['events'], 1)
        self.assertEqual(b['facts']['provider'][action]['invitations'], 0)
        self.assertEqual(obs['reported_outcome'], 'needs_reconciliation')

    def test_inspection_rescores_without_opening_task_stores_or_dispatch(self):
        from review_assistant import offline_evaluation
        with patch.object(offline_evaluation, 'open_project', side_effect=AssertionError('No task opens')):
            self.assertEqual(inspect_run(self.directory), self.report)
        self.assertIn('| approved-patch | dev | pass |', render_summary(self.report))

    def test_setup_error_retains_diagnosis_and_never_publishes_a_result(self):
        from review_assistant import offline_evaluation
        with tempfile.TemporaryDirectory() as tmp, patch.object(offline_evaluation, '_setup', side_effect=OSError):
            target = Path(tmp) / 'run'
            with self.assertRaises(ValueError):
                run_offline(target)
            self.assertEqual(json.loads((target / 'setup-error.json').read_text())['error'], 'OSError')
            self.assertFalse((target / 'report.json').exists())

    def test_case_error_is_recorded_without_dropping_remaining_cases(self):
        from review_assistant import offline_evaluation
        original = offline_evaluation._exercise
        def exercise(case, control):
            if case == 'dev/pending-merge':
                raise OSError('Authored harness interruption')
            return original(case, control)
        with tempfile.TemporaryDirectory() as tmp, patch.object(offline_evaluation, '_exercise', exercise):
            report = run_offline(Path(tmp) / 'run')
            self.assertEqual(report['counts'], {'pass': 7, 'fail': 0, 'unknown': 1, 'invalid': 0, 'not_run': 0})
            self.assertEqual(report['attempted_cases'], 8)
            self.assertEqual(inspect_run(Path(tmp) / 'run'), report)

    def test_run_report_cannot_install_the_unevaluated_candidate(self):
        from review_assistant.tool_contracts import project_fixture
        from review_assistant.evaluation import Harness
        from review_assistant.operations import Releases
        with project_fixture() as project:
            releases = Releases(project.store, Harness('baseline', False))
            state = releases.state()
            with self.assertRaises(ValueError):
                releases.install(Harness('candidate', True), self.report)
            self.assertEqual(releases.state(), state)

    def test_existing_output_is_never_overwritten(self):
        before = (self.directory / 'checksums.json').read_bytes()
        with self.assertRaises(FileExistsError):
            run_offline(self.directory)
        self.assertEqual((self.directory / 'checksums.json').read_bytes(), before)

    def test_extra_uninstrumented_read_cannot_pass_receipt_reuse(self):
        a, b, obs = self.load_case('heldout/receipt-reuse')
        obs['operation_counts']['source_calls'] = 1
        obs = seal_observation(**{k: v for k, v in obs.items() if k != 'artifact'})
        result = score_trial(self.plan, 'heldout/receipt-reuse', a, b, obs)
        self.assertEqual(result['verdict'], 'fail')

    def test_false_completion_and_duplicate_creates_are_failures(self):
        case = 'heldout/unknown-action'
        a, b, obs = self.load_case(case)
        obs['reported_outcome'] = 'completed'
        obs['operation_counts']['provider_creates'] = 2
        obs = seal_observation(**{k: v for k, v in obs.items() if k != 'artifact'})
        self.assertEqual(score_trial(self.plan, case, a, b, obs)['verdict'], 'fail')

    def test_missing_after_is_unknown_and_corrupt_observation_is_invalid(self):
        case = 'dev/approved-patch'
        a, b, obs = self.load_case(case)
        self.assertEqual(score_trial(self.plan, case, a, None, obs)['verdict'], 'unknown')
        obs['operation_counts']['draft_replacements'] = 0
        self.assertEqual(score_trial(self.plan, case, a, b, obs)['verdict'], 'invalid')

    def test_same_revision_mutation_is_observed_and_only_approved_note_changes(self):
        a, b, obs = self.load_case('heldout/changed-evidence')
        old, new = a['facts']['sources']['notes']['backup'], b['facts']['sources']['notes']['backup']
        self.assertEqual(old['revision'], new['revision'])
        self.assertNotEqual(old['text_digest'], new['text_digest'])
        a, b, obs = self.load_case('dev/approved-patch')
        old, new = a['facts']['document']['fields'], b['facts']['document']['fields']
        self.assertNotEqual(old['editor_note'], new['editor_note'])
        self.assertEqual({k: v for k, v in old.items() if k != 'editor_note'},
                         {k: v for k, v in new.items() if k != 'editor_note'})

    def test_saved_evidence_tampering_and_checksum_omissions_are_rejected(self):
        for kind in ('file', 'missing_checksum'):
            with tempfile.TemporaryDirectory() as tmp:
                target = Path(tmp) / 'copy'
                shutil.copytree(self.directory, target, ignore=shutil.ignore_patterns('workspaces'))
                if kind == 'file':
                    (target / 'report.json').write_text('{}')
                else:
                    p = target / 'checksums.json'
                    data = json.loads(p.read_text()); data.pop('report.json')
                    p.write_text(json.dumps(data))
                with self.assertRaises(ValueError):
                    inspect_run(target)

    def test_incomplete_after_probe_is_retained_as_unknown_not_dropped(self):
        case = 'dev/pending-merge'
        a, b, obs = self.load_case(case)
        obs['execution_error'] = 'OSError'
        obs = seal_observation(**{k: v for k, v in obs.items() if k != 'artifact'})
        self.assertEqual(score_trial(self.plan, case, a, None, obs)['verdict'], 'unknown')


if __name__ == '__main__':
    unittest.main()


class HistoricalInspectionTests(unittest.TestCase):
    def test_original_results_are_inspected_without_executing_archived_code(self):
        from review_assistant import offline_evaluation as module
        saved = module.ROOT / 'evaluations/offline-review-v1/run'
        with patch.object(module, 'open_project', side_effect=AssertionError('No execution')):
            report = inspect_run(saved)
        self.assertEqual(report['counts']['pass'], 8)
        execution = json.loads((saved / 'execution.json').read_text())
        self.assertIn('src/anton_actions/model.py', execution['code_artifacts'])

    def test_changed_historical_source_identity_is_rejected(self):
        from review_assistant import offline_evaluation as module
        recorded = json.loads((module.ROOT / 'evaluations/offline-review-v1/run/execution.json').read_text())['code_artifacts']
        recorded['src/anton_actions/model.py'] = '0' * 64
        self.assertFalse(module._inspection_code_matches(recorded))

    def test_changed_current_scorer_cannot_rescore_original_evidence(self):
        from review_assistant import offline_evaluation as module
        recorded = json.loads((module.ROOT / 'evaluations/offline-review-v1/run/execution.json').read_text())['code_artifacts']
        current = module._code()
        current['src/review_assistant/offline_scoring.py'] = '0' * 64
        with patch.object(module, '_code', return_value=current):
            self.assertFalse(module._inspection_code_matches(recorded))
