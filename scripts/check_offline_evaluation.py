"""Inspect saved offline-case evidence and derived tables. Never execute cases."""
import argparse
from pathlib import Path
from review_assistant.offline_evaluation import inspect_run, render_summary

ROOT = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--run-dir', type=Path, default=ROOT / 'evaluations/offline-review-v1/run')
parser.add_argument('--write', action='store_true', help='Refresh the summary from saved evidence, not rerun cases')
args = parser.parse_args()
report = inspect_run(args.run_dir)
summary = render_summary(report)
path = ROOT / 'evaluations/offline-review-v1/summary.qmd'
if args.write:
    path.write_text(summary)
assert path.read_text() == summary, 'Saved offline summary differs; inspect evidence before regenerating'
print(summary)
print('Saved evidence only:', report['counts'], '; no new cases or model calls.')
