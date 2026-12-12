"""Regenerate the reference observations in memory and compare checked-in evidence."""
import json
from pathlib import Path

from anton_actions.patterns import report

root = Path(__file__).resolve().parents[1]
saved = json.loads((root / "evaluations/patterns/results.json").read_text())
fresh = report()
assert saved == fresh, "Pattern observations differ from the current reference code"
assert fresh["total"] == fresh["passed"], "A boundary example failed"
assert len({r["case"] for r in fresh["cases"]}) == fresh["total"], "Duplicate case identities"
print(f"All {fresh['total']} saved boundary observations agree with current code")
