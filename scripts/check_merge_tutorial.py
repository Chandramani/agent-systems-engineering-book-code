"""Reproduce the retained merge continuation; offline invariants, not eval scores."""
import argparse
import json
from pathlib import Path
import re
import shlex
import sqlite3
import subprocess
import sys
import tempfile

from review_assistant.retained_merge import NOTE
from review_assistant.tutorial import STAGES
from review_assistant.workspace import open_project

root = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--write',action='store_true')
args = parser.parse_args()
commands = []
for name in ('foundations','loops','tool-contracts','verification','context-engineering','retrieval',
             'prompt-injection','memory','_authorization','delegation'):
    for block in re.findall(r'```bash\n(.*?)```',(root/'chapters'/f'{name}.qmd').read_text(),re.S):
        for line in block.replace('\\\n',' ').splitlines():
            if line.startswith('python -m review_assistant tutorial '):
                command = shlex.split(line)
                assert command[3:]==['tutorial','--workspace','/tmp/review-project','--stage',command[-1]]
                commands.append(command)
assert [command[-1] for command in commands]==list(STAGES[:34])
observations = []
with tempfile.TemporaryDirectory() as directory:
    before = history = old_receipts = None
    for command in commands:
        stage = command[-1]
        command[0],command[5] = sys.executable,directory
        run = subprocess.run(command,cwd=root,capture_output=True,text=True)
        code = {'action-crash':73,'delegate-crash':74,'delegate-crash-saved':75}.get(stage,0)
        assert run.returncode==code,(stage,run.stdout,run.stderr)
        if code:
            assert run.stdout==''
            continue
        output = json.loads(run.stdout)
        if stage=='delegate-accept':
            with open_project(directory) as project:
                before = project.documents.read('reader',project.current['document_id'])['brief']
                history = project.store.connection.execute('SELECT id,state FROM tasks ORDER BY id').fetchall()
                old_receipts = project.store.connection.execute('SELECT child,attempt,receipt FROM durable_read_attempts '
                    'WHERE receipt IS NOT NULL ORDER BY child,attempt').fetchall()
        if not stage.startswith('merge-'):continue
        body = output['result']
        assert output['historical_task_unchanged']
        row = {'stage':stage,'status':body['status'],'remaining_units':body['remaining_units']}
        if stage=='merge-prepare':
            assert body['conflicts'] and body['patch_conflict'] and body['state']=='pending'
            assert body['evidence_count']==body['contributor_count']==2
            row.update(conflict_groups=1,patch_conflict=True)
        if stage=='merge-inspect':assert body['apply']['status']=='unresolved'
        if stage=='merge-approve':assert body['state']=='approved'
        if stage in {'merge-apply','merge-replay'}:
            edits = 1 if stage=='merge-apply' else 0
            assert body['status']=='confirmed' and body['local_edits_this_run']==edits
            row['local_edits_this_run'] = edits
        with open_project(directory) as project:
            current = project.documents.read('reader',project.current['document_id'])['brief']
            expected = {**before,'editor_note':NOTE} if stage in {'merge-apply','merge-replay'} else before
            assert current==expected
            assert history==project.store.connection.execute('SELECT id,state FROM tasks ORDER BY id').fetchall()
            for child,attempt,receipt in old_receipts:
                assert project.store.connection.execute('SELECT receipt FROM durable_read_attempts '
                    'WHERE child=? AND attempt=?',(child,attempt)).fetchone()[0]==receipt
        observations.append(row)
    with sqlite3.connect(Path(directory)/'checkpoints.sqlite') as db:
        allocation,remaining = db.execute('SELECT initial_units,remaining FROM durable_reader_pools').fetchone()
        attempts,receipts = db.execute('SELECT COUNT(*),COUNT(receipt) FROM durable_read_attempts').fetchone()
        state,decision,body = db.execute('SELECT state,decision,body FROM delegation_merges').fetchone()
        decision,body = json.loads(decision),json.loads(body)
        assert state=='confirmed' and decision['selected_proposal']=='review-1/primary-reader'
        assert len(body['claims'])==2 and body['conflicts'] and body['patch_conflict']
        assert all(v['source']['origin']=='external_source' for v in body['evidence'].values())
        assert db.execute('SELECT COUNT(*) FROM review_preferences').fetchone()[0]==0
    with sqlite3.connect(Path(directory)/'provider.sqlite') as db:
        events,invitations = db.execute('SELECT COUNT(*),COALESCE(SUM(invitations),0) FROM events').fetchone()
    assert (allocation,remaining,attempts,receipts,events,invitations)==(4,0,4,3,1,0)
report = {'kind':'retained-offline-merge-walkthrough','model_calls':0,'real_external_mutations':0,
          'observations':observations,'persisted_truth':{'allocation':allocation,'remaining':remaining,
          'attempts':attempts,'receipts':receipts,'merge_state':state,'alternatives_retained':True,
          'historical_tasks_and_receipts_unchanged':True,'only_editor_note_changed':True,
          'prior_simulated_events':events,'invitations':invitations},
          'limitations':'Literal structured review-focus disagreement, not semantic contradiction detection. '
          'Scripted trusted host approval; local editor-note replacement, no model or production study.'}
lines = ['<!-- Generated by scripts/check_merge_tutorial.py --write; do not edit. -->','',
         '| Reader stage | Recorded local state |','|:--|:--|']
for row in observations:lines.append(f"| {row['stage']} | {row['status']} |")
lines += ['',': Retained coordinator integration {#tbl-retained-merge tbl-colwidths="[55,45]"}']
for path,expected in {root/'examples/retained-merge/observations.json':json.dumps(report,indent=2)+'\n',
                      root/'examples/retained-merge/summary.qmd':'\n'.join(lines)+'\n'}.items():
    if args.write:
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(expected)
    assert path.read_text()==expected,f'Merge walkthrough differs: {path}'
print('Retained merge preserves alternatives, requires approval, edits only the existing note and replays without dispatch')
