"""Reproduce retained learning preparation without model calls or promotion."""
import argparse
import json
from pathlib import Path
import re
import shlex
import sqlite3
import subprocess
import sys
import tempfile

from review_assistant.learning import BASELINE
from review_assistant.tutorial import STAGES
from review_assistant.workspace import open_project

root = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--write',action='store_true')
args = parser.parse_args()
commands = []
for name in ('foundations','loops','tool-contracts','verification','context-engineering','retrieval',
             'prompt-injection','memory','_authorization','delegation','evaluation','improvement'):
    for block in re.findall(r'```bash\n(.*?)```',(root/'chapters'/f'{name}.qmd').read_text(),re.S):
        for line in block.replace('\\\n',' ').splitlines():
            if line.startswith('python -m review_assistant tutorial '):
                command = shlex.split(line)
                assert command[3:]==['tutorial','--workspace','/tmp/review-project','--stage',command[-1]]
                commands.append(command)
assert [command[-1] for command in commands]==list(STAGES[:45])
observations = []
with tempfile.TemporaryDirectory() as directory:
    before = history = attempts = merges = sources = None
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
        if stage=='merge-replay':
            with open_project(directory) as project:
                before = project.documents.read('reader',project.current['document_id'])
                db = project.store.connection
                history = db.execute('SELECT id,state FROM tasks ORDER BY id').fetchall()
                attempts = db.execute('SELECT * FROM durable_read_attempts ORDER BY parent,child,attempt').fetchall()
                merges = db.execute('SELECT * FROM delegation_merges ORDER BY parent,id').fetchall()
            sources = (Path(directory)/'tutorial-sources.json').read_bytes()
        if not stage.startswith('learning-'):continue
        body = output['result']
        assert output['historical_task_unchanged']
        assert body['active_handoff']['configuration']==BASELINE
        row = {'stage':stage,'status':body['status']}
        if stage=='learning-analyze':
            assert len(body['signals'])==4 and all(not s['recurrence_eligible'] for s in body['signals'])
            assert all(s['distinct_supporting_tasks']==1 and s['attention_units']==1 for s in body['signals'])
            assert [s['observed_units'] for s in body['signals']]==[3,3,1,1]
            row['distinct_supporting_tasks'] = 1
            row['recurrence_eligible'] = False
        if stage=='learning-preview':
            assert body['mode']=='shadow_format_preview' and not body['promotable']
            assert all(item['detail'] is None for item in body['baseline'])
            assert sum(bool(item['detail']) for item in body['candidate'])==1
            row['candidate_detail_rows'] = 1
        if stage in {'learning-prepare','learning-review','learning-status'}:
            assert not body['promotable'] and body['evaluation']=='not_run'
            assert not body['recurrence_eligible']
            row.update(evaluation='not_run',promotable=False)
        with open_project(directory) as project:
            assert project.documents.read('reader',project.current['document_id'])==before
            db = project.store.connection
            assert history==db.execute('SELECT id,state FROM tasks ORDER BY id').fetchall()
            assert attempts==db.execute('SELECT * FROM durable_read_attempts ORDER BY parent,child,attempt').fetchall()
            assert merges==db.execute('SELECT * FROM delegation_merges ORDER BY parent,id').fetchall()
        assert sources==(Path(directory)/'tutorial-sources.json').read_bytes()
        observations.append(row)
    with sqlite3.connect(Path(directory)/'checkpoints.sqlite') as db:
        snapshot = json.loads(db.execute('SELECT body FROM learning_snapshots').fetchone()[0])
        candidate,decision = db.execute('SELECT body,decision FROM learning_candidates').fetchone()
        candidate,decision = json.loads(candidate),json.loads(decision)
        assert decision['status']=='approved_for_evaluation'
        assert len(snapshot['observations'])==8 and len(candidate['evidence_ids'])==1
        assert candidate['configuration']['detail_codes']==['first_read_completion']
        assert len(candidate['unacted_signals'])==3
        assert snapshot['historical_execution_version']=='unrecorded'
        assert 'SYSTEM UPDATE' not in json.dumps(snapshot) and 'attacker@example.test' not in json.dumps(snapshot)
        assert db.execute('SELECT COUNT(*) FROM learning_revision_events').fetchone()[0]==1
        assert json.loads(db.execute('SELECT body FROM learning_handoff_baselines').fetchone()[0])==BASELINE
        assert db.execute('SELECT COUNT(*) FROM review_preferences').fetchone()[0]==0
        assert db.execute('SELECT remaining FROM durable_reader_pools').fetchone()[0]==0
        assert db.execute("SELECT 1 FROM sqlite_master WHERE name='review_release'").fetchone() is None
    with sqlite3.connect(Path(directory)/'provider.sqlite') as db:
        events,invitations = db.execute('SELECT COUNT(*),COALESCE(SUM(invitations),0) FROM events').fetchone()
    assert (events,invitations)==(1,0)
report = {'kind':'retained-offline-learning-walkthrough','model_calls':0,'real_external_mutations':0,
          'observations':observations,'persisted_truth':{'observations':8,'signal_families':4,
          'distinct_parent_tasks':1,'recurrence_eligible':False,'candidate_status':decision['status'],
          'evaluation':'not_run','promotable':False,'baseline_unchanged':True,
          'historical_tasks_attempts_merges_sources_and_draft_unchanged':True,
          'prior_simulated_events':events,'invitations':invitations},
          'limitations':'Metadata-only local diagnostics and an authored handoff-format candidate. '
          'Single parent task, no recurring-task inference, historical execution version unrecorded, '
          'no model evaluation, before/after regression study or activation.'}
lines = ['<!-- Generated by scripts/check_learning_tutorial.py --write; do not edit. -->','',
         '| Reader stage | Recorded local state |','|:--|:--|']
for row in observations:lines.append(f"| {row['stage']} | {row['status']} |")
lines += ['',': Retained learning preparation {#tbl-retained-learning tbl-colwidths="[50,50]"}']
for path,expected in {root/'examples/retained-learning/observations.json':json.dumps(report,indent=2)+'\n',
                      root/'examples/retained-learning/summary.qmd':'\n'.join(lines)+'\n'}.items():
    if args.write:
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(expected)
    assert path.read_text()==expected,f'Learning walkthrough differs: {path}'
print('Retained learning diagnoses four signals, previews an inactive candidate and preserves the baseline without evaluation')
