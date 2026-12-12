"""Saved-record integrity checks, not a model evaluation."""
import copy
import importlib.util
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('brief_quality', ROOT/'scripts/check_brief_quality.py')
reader = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reader)


class QualityStudyTests(unittest.TestCase):
    def setUp(self):
        self.study = json.loads((ROOT/'evaluations/meeting-brief-quality/study.json').read_text())

    def reseal(self):
        self.study['artifact'] = reader.digest({k:v for k,v in self.study.items() if k!='artifact'})

    def test_saved_records_and_generated_tables(self):
        self.assertAlmostEqual(reader.validate(self.study),1.545992)
        for name,text in reader.tables(self.study).items():
            self.assertEqual((ROOT/'evaluations/meeting-brief-quality'/name).read_text(),text)
        self.assertEqual(sum(len(r['rows']) for r in self.study['runs']),50)

    def test_cannot_promote_unknown_semantic_quality(self):
        self.study['runs'][-1]['rows'][0]['score']['semantic_verdict']='pass'
        self.reseal()
        with self.assertRaises(AssertionError):reader.validate(self.study)

    def test_run_cannot_silently_receive_another_two_dollars(self):
        self.study['runs'][-1]['manifest']['budget_limit']=2
        self.reseal()
        with self.assertRaises(AssertionError):reader.validate(self.study)

    def test_claim_edit_does_not_keep_old_capture_identity(self):
        cap=self.study['runs'][-1]['rows'][0]['capture']
        answer=json.loads(cap['answer']);answer['claims'][0]['text']='An invented decision.'
        cap['answer']=json.dumps(answer)
        self.reseal()
        with self.assertRaises(AssertionError):reader.validate(self.study)

    def test_fixture_edit_does_not_keep_old_fixture_identity(self):
        self.study['cases'][0]['request']='Another task entirely.'
        self.reseal()
        with self.assertRaises(AssertionError):reader.validate(self.study)


if __name__=='__main__':unittest.main()
