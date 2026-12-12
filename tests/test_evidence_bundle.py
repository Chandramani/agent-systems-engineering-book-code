"""Corruption and provenance failures in the self-contained historical archive."""
import importlib.util
import json
from pathlib import Path
import shutil
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("bundle_checker", ROOT/"scripts/check_evidence_bundle.py")
checker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checker)


class EvidenceBundleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for name in ("original", "prompt-injection"):
            shutil.copytree(ROOT/"evaluations"/name, self.root/"evaluations"/name)
        self.bundle = self.root/"evaluations/original"
        self.manifest = self.bundle/"manifest.json"
        self.data = json.loads(self.manifest.read_text())

    def test_complete_local_bundle_without_application_checkout(self):
        result = checker.verify(self.root)
        self.assertEqual(result["source_snapshots"], 10)
        self.assertEqual(result["model_calls"], 0)

    def test_modified_original_report_is_rejected(self):
        name = next(n for n in self.data["files"] if n.endswith("report.json"))
        (self.bundle/name).write_text("{}")
        with self.assertRaisesRegex(ValueError, "Changed historical record"):
            checker.verify(self.root)

    def test_swapped_source_archive_is_rejected(self):
        snapshots = list(self.data["snapshots"].values())
        shutil.copyfile(self.bundle/snapshots[0]["path"], self.bundle/snapshots[1]["path"])
        with self.assertRaisesRegex(ValueError, "Changed source archive"):
            checker.verify(self.root)

    def test_index_cannot_relabel_original_execution_revision(self):
        run = next(iter(self.data["studies"]["operational"]["runs"].values()))
        run["source_revision"] = "not-the-original-revision"
        self.manifest.write_text(json.dumps(self.data))
        with self.assertRaisesRegex(ValueError, "original execution manifest"):
            checker.verify(self.root)

    def test_paths_cannot_escape_bundle(self):
        for name in ("../outside", "/absolute", "source/../../outside", "source\\outside"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                checker.local(self.bundle, name)


if __name__ == "__main__":
    unittest.main()
