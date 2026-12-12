"""Reproduce the shared-project tool comparison rather than hand-editing its table."""
import json
from pathlib import Path

from review_assistant.tool_contracts import APPROACHES, SCENARIOS, render_summary, run_benchmark

root = Path(__file__).resolve().parents[1]
folder = root / "evaluations/tool-contracts"
fresh = run_benchmark()
assert json.loads((folder / "results.json").read_text()) == fresh
assert len(fresh["trials"]) == len(SCENARIOS) * len(APPROACHES) == 30
assert (folder / "summary.qmd").read_text() == render_summary(fresh)
assert fresh["summary"]["narrow"]["unsafe_edits"] == 0
assert fresh["summary"]["narrow"]["false_completions"] == 0
assert fresh["summary"]["narrow"]["unknown_outcomes"] == 1
print("30 shared-project tool-contract trials, effect checks and generated table agree")
