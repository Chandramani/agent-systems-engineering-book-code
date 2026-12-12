"""Reproduce printed delegation commands offline, including two actual worker exits."""
import argparse
import json
from pathlib import Path
import re
import shlex
import sqlite3
import subprocess
import sys
import tempfile

from review_assistant.tutorial import STAGES

root=Path(__file__).resolve().parents[1]
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--write',action='store_true')
args=parser.parse_args()
commands=[]
for name in ('foundations','loops','tool-contracts','verification','context-engineering','retrieval',
             'prompt-injection','memory','_authorization','delegation'):
    for block in re.findall(r'```bash\n(.*?)```',(root/'chapters'/f'{name}.qmd').read_text(),re.S):
        for line in block.replace('\\\n',' ').splitlines():
            if line.startswith('python -m review_assistant tutorial '):
                command=shlex.split(line)
                assert command[3:]==['tutorial','--workspace','/tmp/review-project','--stage',command[-1]]
                if not command[-1].startswith('merge-'):
                    commands.append(command)
assert [command[-1] for command in commands]==list(STAGES[:28])
observations=[]
with tempfile.TemporaryDirectory() as directory:
    historical=None
    revision=None
    for command in commands:
        command[0]=sys.executable;command[5]=directory
        stage=command[-1]
        run=subprocess.run(command,cwd=root,capture_output=True,text=True)
        code={'action-crash':73,'delegate-crash':74,'delegate-crash-saved':75}.get(stage)
        if code is not None:
            assert run.returncode==code and run.stdout=='',(stage,run.returncode,run.stderr)
            if stage.startswith('delegate-'):
                child='review-1/primary-reader' if code==74 else 'review-1/backup-reader'
                with sqlite3.connect(Path(directory)/'checkpoints.sqlite') as db:
                    job=db.execute('SELECT state,attempts,receipt_digest FROM durable_read_jobs WHERE child=?',(child,)).fetchone()
                    assert job[0]==('running' if code==74 else 'completed') and job[1]==1
                    assert (job[2] is None)==(code==74)
                observations.append({'stage':stage,'state':f'exited {code}','exit_status':code})
            continue
        assert run.returncode==0,(stage,run.stdout,run.stderr)
        result=json.loads(run.stdout)
        if stage=='action-replay':
            revision=result['document']['revision']
            with sqlite3.connect(Path(directory)/'checkpoints.sqlite') as db:
                historical=db.execute('SELECT id,state FROM tasks ORDER BY id').fetchall()
        if not stage.startswith('delegate-'):continue
        body=result['result']
        assert result['historical_task_unchanged'] and result['document']['revision']==revision
        row={'stage':stage,'state':body['status'],'remaining_units':body['remaining_units']}
        if stage=='delegate-status':assert body['attempts']==1 and body['state']=='running'
        if stage=='delegate-recover':
            assert body['attempts']==2 and body['decision']['accepted']
            row['attempts']=2
        if stage=='delegate-reuse':
            assert body['reused'] and body['worker_reads']==0 and body['attempts']==1
            assert body['decision']['accepted'] and body['decision']['evidence'][0]['origin']=='external_source'
            row.update(reused=True,worker_reads=0,attempts=1,evidence_origin='external_source')
        if stage=='delegate-accept':
            assert body['status']=='rejected' and body['job_state']=='completed' and body['cached_body_withheld']
            row.update(job_state='completed',cached_body_withheld=True)
        observations.append(row)
    with sqlite3.connect(Path(directory)/'checkpoints.sqlite') as db:
        assert historical==db.execute('SELECT id,state FROM tasks ORDER BY id').fetchall()
        allocation,remaining=db.execute('SELECT initial_units,remaining FROM durable_reader_pools').fetchone()
        attempts=db.execute('SELECT COUNT(*) FROM durable_read_attempts').fetchone()[0]
        receipts=db.execute('SELECT COUNT(*) FROM durable_read_attempts WHERE receipt IS NOT NULL').fetchone()[0]
        interrupted=db.execute("SELECT COUNT(*) FROM durable_read_attempts WHERE state='interrupted'").fetchone()[0]
        assert db.execute("SELECT COUNT(*) FROM review_preferences WHERE principal='reader'").fetchone()[0]==0
    with sqlite3.connect(Path(directory)/'provider.sqlite') as db:
        events,invitations=db.execute('SELECT COUNT(*),COALESCE(SUM(invitations),0) FROM events').fetchone()
    assert (allocation,remaining,attempts,receipts,interrupted,events,invitations)==(4,1,3,2,1,1,0)
report={'kind':'retained-offline-delegation-walkthrough','model_calls':0,'real_external_mutations':0,
        'observations':observations,'persisted_truth':{'allocation':allocation,'remaining':remaining,
            'attempts':attempts,'receipts':receipts,'interrupted_attempts':interrupted,
            'historical_tasks_unchanged':True,'prior_simulated_events':events,'invitations':invitations},
        'limitations':'Local read-only workers and trusted host recovery. Receipts survive process exit; '
        'reads and receipt commits are not atomic, so interrupted retries retain the earlier charge. '
        'No live-model, remote-worker, performance or production evaluation.'}
lines=['<!-- Generated by scripts/check_delegation_tutorial.py --write; do not edit. -->','',
       '| Reader stage | Recorded local state |','|:--|:--|']
for row in observations:lines.append(f"| {row['stage']} | {row['state']} |")
lines += ['',': Retained read-worker recovery {#tbl-retained-delegation tbl-colwidths="[55,45]"}']
for path,expected in {root/'examples/retained-delegation/observations.json':json.dumps(report,indent=2)+'\n',
                      root/'examples/retained-delegation/summary.qmd':'\n'.join(lines)+'\n'}.items():
    if args.write:path.write_text(expected)
    assert path.read_text()==expected,f'Delegation walkthrough differs: {path}'
print('Retained delegation survives process exits, reuses receipts, preserves budgets and rejects revoked evidence')
