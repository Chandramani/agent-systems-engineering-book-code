"""Ensure the embedded results table represents the checked-in trial evidence."""

import json
from pathlib import Path

from anton_actions.benchmark import SCENARIOS, render_summary, summarize

root = Path(__file__).resolve().parents[1]
folder = root / "evaluations/reliable-actions"
result = json.loads((folder / "results.json").read_text())
assert result["summary"] == summarize(result["trials"]), "Summary differs from trial evidence"
assert len(result["trials"]) == 2 * len(SCENARIOS) * result["trials_per_scenario"]
assert (folder / "summary.qmd").read_text() == render_summary(result)
print("Results, trial counts and embedded table agree")
