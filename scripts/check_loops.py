"""Ensure saved Chapter 2 observations and embedded table match the current harness."""
import json
from pathlib import Path

from review_assistant.benchmark import APPROACHES, SCENARIOS, render_summary, run_benchmark
from review_assistant.completion_examples import run_examples

root = Path(__file__).resolve().parents[1]
folder = root / "evaluations/loops"
saved = json.loads((folder / "results.json").read_text())
fresh = run_benchmark()
assert saved == fresh, "Saved loop traces differ from current deterministic schedules"
assert len(saved["trials"]) == len(SCENARIOS) * len(APPROACHES)
assert (folder / "summary.qmd").read_text() == render_summary(fresh)
assert all(not r["false_completion"] for r in fresh["trials"])
print("33 loop trials, outcome checks, traces and generated summary agree")
completion = json.loads((folder / "completion-strategies.json").read_text())
assert completion == run_examples(), "Completion examples differ from current code"
assert completion["passed"] == completion["total"] == 14
print("14 saved completion boundary examples agree with current code")
