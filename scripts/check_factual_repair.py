"""Reproduce the new factual-repair protocol separately from retained benchmarks."""
import argparse
import json
from pathlib import Path
from review_assistant.factual_examples import run_examples, render_summary

root = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--write',action='store_true')
args = parser.parse_args()
report = run_examples()
assert report['summary']['false_acceptances'] == 0
assert all(row['historical_task_unchanged'] for row in report['trials'])
rows = {row['scenario']:row for row in report['trials']}
assert rows['moved_event']['status']=='accepted' and rows['moved_event']['current_schedule_correct']
assert rows['unchanged']['repair_attempts']==0 and not rows['unchanged']['artifact_changed']
assert rows['lost_response']['status']=='unknown' and rows['lost_response']['artifact_changed']
assert not rows['collateral_fault']['protected_content_preserved']
assert rows['collateral_fault']['status']=='unresolved'
for name in ('extra_field','wrong_time','stale_document','evidence_changed','access_revoked',
             'note_changed','source_regression','budget_exhausted'):
    assert not rows[name]['artifact_changed'], name
for path,expected in {
    root/'evaluations/factual-repair/results.json':json.dumps(report,indent=2)+'\n',
    root/'evaluations/factual-repair/summary.qmd':render_summary(report),
}.items():
    if args.write:
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(expected)
    assert path.read_text()==expected, f'Factual repair evidence differs: {path}'
print('Twelve factual-repair cases, independent effect checks and generated table agree')
