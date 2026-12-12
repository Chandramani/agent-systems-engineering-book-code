"""Reproduce evaluation preparation only: no scenario execution, scoring or model calls."""
import argparse
import json
from pathlib import Path
import re
import shlex
import sqlite3
import subprocess
import sys
import tempfile

from review_assistant.eval_contracts import validate_plan
from review_assistant.tutorial import STAGES
from review_assistant.workspace import open_project

root = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--write',action='store_true')
args = parser.parse_args()
commands = []
for name in ('foundations','loops','tool-contracts','verification','context-engineering','retrieval',
             'prompt-injection','memory','_authorization','delegation','evaluation'):
    for block in re.findall(r'```bash\n(.*?)```',(root/'chapters'/f'{name}.qmd').read_text(),re.S):
        for line in block.replace('\\\n',' ').splitlines():
            if line.startswith('python -m review_assistant tutorial '):
                command = shlex.split(line)
                assert command[3:]==['tutorial','--workspace','/tmp/review-project','--stage',command[-1]]
                commands.append(command)
assert [command[-1] for command in commands]==list(STAGES[:38])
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
        if not stage.startswith('eval-'):continue
        body = output['result']
        assert output['historical_task_unchanged'] and body['evaluation']=='not_run'
        row = {'stage':stage,'status':body['status'],'evaluation':'not_run'}
        if stage=='eval-plan':assert body['case_count']==8
        if stage=='eval-status':
            assert body['counts']==dict.fromkeys(('pass','fail','unknown','invalid'),0)|{'not_run':8}
            assert body['boundary_pass_fraction'] is None and body['attempted_cases']==0
            assert not body['comparison_eligible'] and not body['promote']
            assert all(case['verdict']=='not_run' for case in body['cases'])
            assert body['cost']=={'settled_tokens':None,'usd':None,'wall_seconds':None}
            row.update(not_run_cases=8,boundary_pass_fraction=None,promote=False)
        with open_project(directory) as project:
            assert project.documents.read('reader',project.current['document_id'])==before
            db = project.store.connection
            assert history==db.execute('SELECT id,state FROM tasks ORDER BY id').fetchall()
            assert attempts==db.execute('SELECT * FROM durable_read_attempts ORDER BY parent,child,attempt').fetchall()
            assert merges==db.execute('SELECT * FROM delegation_merges ORDER BY parent,id').fetchall()
        assert sources==(Path(directory)/'tutorial-sources.json').read_bytes()
        observations.append(row)
    with sqlite3.connect(Path(directory)/'checkpoints.sqlite') as db:
        plan = validate_plan(json.loads(db.execute('SELECT body FROM review_eval_plans').fetchone()[0]))
        bundle = json.loads(db.execute('SELECT body FROM review_eval_bundles').fetchone()[0])
        assert len(plan['cases'])==8 and bundle['phase']=='inventory'
        assert plan['baseline_artifact'] is None and plan['candidate_artifact'] is None
        assert bundle['plan_artifact']==plan['artifact']
        facts = bundle['facts']
        assert facts['readers']['remaining']==0 and facts['readers']['recorded_attempts']==4
        assert facts['provider']['review-1:follow-up']['events']==1
        assert facts['provider']['review-1:follow-up']['invitations']==0
        assert 'SYSTEM UPDATE' not in json.dumps(bundle) and 'attacker@example.test' not in json.dumps(bundle)
        assert db.execute('SELECT COUNT(*) FROM review_preferences').fetchone()[0]==0
        assert db.execute("SELECT 1 FROM sqlite_master WHERE name='review_release'").fetchone() is None
report = {'kind':'retained-offline-evaluation-preparation','model_calls':0,'evaluation_cases_executed':0,
          'observations':observations,'persisted_truth':{'planned_cases':8,'not_run_cases':8,
          'inventory_validated':True,'scores':None,'comparison_eligible':False,'promote':False,
          'task_draft_attempts_merges_and_sources_unchanged':True,'prior_simulated_events':1,'invitations':0},
          'limitations':'Plan and metadata inventory only, not before/after trials or behavioral evaluation. '
          'Historical execution identity unrecorded; local probes are not an atomic distributed snapshot.'}
lines = ['<!-- Generated by scripts/check_evaluation_tutorial.py --write; do not edit. -->','',
         '| Reader stage | Recorded preparation state |','|:--|:--|']
for row in observations:lines.append(f"| {row['stage']} | {row['status']} |")
lines += ['',': Retained evaluation preparation {#tbl-retained-evaluation tbl-colwidths="[50,50]"}']
for path,expected in {root/'examples/retained-evaluation/observations.json':json.dumps(report,indent=2)+'\n',
                      root/'examples/retained-evaluation/summary.qmd':'\n'.join(lines)+'\n'}.items():
    if args.write:
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(expected)
    assert path.read_text()==expected,f'Evaluation preparation differs: {path}'
print('Eight evaluation contracts prepared with validated inventory; all cases remain not_run and scores remain null')
