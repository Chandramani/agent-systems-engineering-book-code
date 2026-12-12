"""Reproduce the connected local journey without altering frozen benchmark protocols."""
import argparse
import json
from pathlib import Path
from review_assistant.curriculum import run_curriculum, render_summary

root = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--write',action='store_true')
args = parser.parse_args()
report = run_curriculum()
assert report['historical_task_unchanged']
assert [x['chapter'] for x in report['stages']] == list(range(4,14))
rows = {x['chapter']:x['observation'] for x in report['stages']}
assert rows[4]['status']=='accepted' and rows[4]['repairs']==1
assert rows[7]['edit']=='out_of_scope' and rows[7]['memory']=='denied' and rows[7]['artifact_unchanged']
assert rows[8]['version']==2 and rows[8]['foreign'] is None and rows[8]['expired'] is None
assert rows[9]['unapproved']=='denied' and rows[9]['after_timeout']=='unknown'
assert rows[10]['accepted'] and not rows[10]['forged_accepted']
assert rows[11]['diagnosis']['boundary']=='context_selection'
assert rows[12]['gate']['promote']
assert rows[13]['pending_preserved']=='unknown' and rows[13]['recovered']=='succeeded'
assert rows[13]['provider_truth']=={'events':1,'invitations':0} and rows[13]['paused']
paths = {root/'evaluations/continuing-project/results.json':json.dumps(report,indent=2)+'\n',
         root/'evaluations/continuing-project/summary.qmd':render_summary(report)}
for path,expected in paths.items():
    if args.write:
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(expected)
    assert path.read_text()==expected, f'Connected journey differs: {path.name}'
print('Ten connected offline stages, lineage, actual effects and generated observations agree')
