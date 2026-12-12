"""Reproduce the complete retained offline tutorial through local operations."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import re
import shlex
import sqlite3
import subprocess
import sys
import tempfile

from review_assistant.tutorial import STAGES
from review_assistant.workspace import open_project

root = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--write',action='store_true')
args = parser.parse_args()
commands = []
for name in ('foundations','loops','tool-contracts','verification','context-engineering','retrieval',
             'prompt-injection','memory','_authorization','delegation','evaluation','improvement','operations'):
    for block in re.findall(r'```bash\n(.*?)```',(root/'chapters'/f'{name}.qmd').read_text(),re.S):
        for line in block.replace('\\\n',' ').splitlines():
            if line.startswith('python -m review_assistant tutorial '):
                command = shlex.split(line)
                assert command[3:]==['tutorial','--workspace','/tmp/review-project','--stage',command[-1]]
                commands.append(command)
assert [command[-1] for command in commands]==list(STAGES)
observations = []
with tempfile.TemporaryDirectory() as directory:
    saved = {}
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
        if stage=='learning-status':
            with open_project(directory) as project:
                saved['document'] = project.documents.read('reader',project.current['document_id'])
                db = project.store.connection
                for table in ('tasks','durable_read_jobs','durable_read_attempts','delegation_merges',
                              'learning_snapshots','learning_candidates','learning_handoff_baselines',
                              'review_eval_plans','review_eval_bundles'):
                    saved[table] = db.execute('SELECT * FROM '+table+' ORDER BY rowid').fetchall()
            saved['sources'] = (Path(directory)/'tutorial-sources.json').read_bytes()
            with closing(sqlite3.connect(Path(directory)/'actions.sqlite')) as db:
                for table in ('actions','history','durable_grants','grant_admissions'):
                    saved[table] = db.execute('SELECT * FROM '+table+' ORDER BY rowid').fetchall()
        if not stage.startswith('ops-'):continue
        body = output['result']
        row = {'stage':stage,'status':body['status']}
        if stage=='ops-check':assert body['compatible'] and body['migration']=='not_attempted'
        else:assert output['historical_task_unchanged']
        if stage=='ops-block':assert body['blocked']==['new_task','new_reader','draft_edit']
        if stage=='ops-reconcile':
            assert body['status']=='succeeded' and body['provider_creates']==0
            row['provider_creates'] = 0
        if stage=='ops-rollback':
            assert body['status']=='unavailable' and body['paused']
            row['reason'] = body['reason']
        if stage=='ops-final':
            assert body['control']['generation']==2 and not body['control']['paused']
            inventory = body['inventory']
            assert inventory['historical_interrupted_attempts']==1 and inventory['pending_children']==[]
            assert inventory['remaining_read_units']==0 and inventory['unresolved_actions']==[]
            assert inventory['release'] is None and len(inventory['inactive_candidates'])==1
            candidate = inventory['inactive_candidates'][0]
            assert candidate['status']=='approved_for_evaluation' and candidate['evaluation']=='not_run' and not candidate['active']
            assert len(inventory['evaluation_plans'])==1 and inventory['evaluation_plans'][0]['planned_cases']==8
            row.update(generation=2,paused=False,remaining_read_units=0,inactive_candidates=1,evaluation='not_run')
        with open_project(directory) as project:
            assert project.documents.read('reader',project.current['document_id'])==saved['document']
            db = project.store.connection
            for table in ('tasks','durable_read_jobs','durable_read_attempts','delegation_merges',
                          'learning_snapshots','learning_candidates','learning_handoff_baselines',
                          'review_eval_plans','review_eval_bundles'):
                assert saved[table]==db.execute('SELECT * FROM '+table+' ORDER BY rowid').fetchall(),table
            if stage in {'ops-pause','ops-block','ops-reconcile','ops-rollback'}:
                assert db.execute('SELECT paused FROM workspace_operations').fetchone()[0]==1
        assert saved['sources']==(Path(directory)/'tutorial-sources.json').read_bytes()
        with closing(sqlite3.connect(Path(directory)/'actions.sqlite')) as db:
            for table in ('actions','history','durable_grants','grant_admissions'):
                assert saved[table]==db.execute('SELECT * FROM '+table+' ORDER BY rowid').fetchall(),table
        observations.append(row)
    with closing(sqlite3.connect(Path(directory)/'checkpoints.sqlite')) as db:
        assert db.execute('SELECT generation,paused FROM workspace_operations').fetchone()==(2,0)
        assert [row[0] for row in db.execute('SELECT decision FROM operations_events ORDER BY id')]==[
            'enable','pause','rollback_unavailable','resume']
        assert db.execute('SELECT COUNT(*) FROM review_preferences').fetchone()[0]==0
    with closing(sqlite3.connect(Path(directory)/'provider.sqlite')) as db:
        assert db.execute('SELECT COUNT(*),SUM(invitations) FROM events').fetchone()==(1,0)
report = {'kind':'retained-offline-operations-rehearsal','model_calls':0,'evaluation_cases_executed':0,
          'real_external_mutations':0,'observations':observations,'persisted_truth':{
          'final_generation':2,'final_paused':False,'task_draft_read_merge_eval_learning_and_source_history_unchanged':True,
          'action_payloads_provider_keys_grants_and_history_unchanged':True,'remaining_read_units':0,
          'evaluation':'not_run','inactive_candidates':1,'release_installed':False,
          'rollback':'unavailable_no_previous_release','prior_simulated_events':1,'invitations':0},
          'limitations':'Trusted local principal and cooperating writers; compatibility checks known schemas only. '
          'Pause cannot cancel admitted remote calls. No evaluation, deployment or migration study.'}
lines = ['<!-- Generated by scripts/check_operations_tutorial.py --write; do not edit. -->','',
         '| Reader stage | Recorded local state |','|:--|:--|']
for row in observations:lines.append(f"| {row['stage']} | {row['status']} |")
lines += ['',': Retained operations rehearsal {#tbl-retained-operations tbl-colwidths="[50,50]"}']
for path,expected in {root/'examples/retained-operations/observations.json':json.dumps(report,indent=2)+'\n',
                      root/'examples/retained-operations/summary.qmd':'\n'.join(lines)+'\n'}.items():
    if args.write:
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(expected)
    assert path.read_text()==expected,f'Operations rehearsal differs: {path}'
print('Complete retained path checks compatible reopen, paused admissions, inspection, rollback refusal and explicit resume')
