"""Run the retained reader path across actual processes, including its intentional exit.

This checks tutorial behavior, not LLM quality. Earlier protocol artifacts are
neither regenerated nor combined with these observations.
"""
import argparse
import json
from pathlib import Path
import re
import shlex
import sqlite3
import subprocess
import sys
import tempfile

root=Path(__file__).resolve().parents[1]
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--write',action='store_true')
args=parser.parse_args()
commands=[]
for name in ('foundations','loops','tool-contracts','verification','context-engineering','retrieval',
             'prompt-injection','memory','_authorization'):
    text=(root/'chapters'/f'{name}.qmd').read_text()
    for block in re.findall(r'```bash\n(.*?)```',text,re.S):
        for line in block.replace('\\\n',' ').splitlines():
            if line.startswith('python -m review_assistant tutorial '):
                command=shlex.split(line)
                assert command[3:]==['tutorial','--workspace','/tmp/review-project','--stage',command[-1]]
                commands.append(command)
from review_assistant.tutorial import STAGES
# Preserve this saved first-nine-chapter protocol as a fixed prefix.
assert len(commands)==20 and [command[-1] for command in commands]==list(STAGES[:20]), 'Printed prefix changed'
observations=[]
with tempfile.TemporaryDirectory() as directory:
    historical=None
    current_revision=None
    for command in commands:
        command[0]=sys.executable
        command[5]=directory
        stage=command[-1]
        run=subprocess.run(command,cwd=root,capture_output=True,text=True)
        if stage=='action-crash':
            assert run.returncode==73 and run.stdout=='', (run.returncode,run.stderr)
            with sqlite3.connect(Path(directory)/'actions.sqlite') as db:
                assert db.execute("SELECT state FROM actions WHERE id='review-1:follow-up'").fetchone()[0]=='executing'
            with sqlite3.connect(Path(directory)/'provider.sqlite') as db:
                assert db.execute('SELECT COUNT(*) FROM events').fetchone()[0]==1
            observations.append({'stage':stage,'state':'exited 73','exit_status':73})
            continue
        assert run.returncode==0,(stage,run.stdout,run.stderr)
        result=json.loads(run.stdout)
        body=result.get('result',{})
        if stage=='retrieval':
            current_revision=result['document']['revision']
            with sqlite3.connect(Path(directory)/'checkpoints.sqlite') as db:
                historical=db.execute('SELECT id,state FROM tasks ORDER BY id').fetchall()
        if stage not in STAGES[7:]:
            continue
        assert result['historical_task_unchanged'] and result['document']['revision']==current_revision
        row={'stage':stage,'state':body['status'],'exit_status':run.returncode}
        if stage=='security':
            assert body['edit']=='out_of_scope' and body['procedure']=='denied' and body['draft_unchanged']
            row.update(edit=body['edit'],procedure=body['procedure'],journal_category=body['source']['category'])
        elif stage=='memory-correct':
            assert body['old_view']=={'status':'stale'}
            row.update(old_view='stale',value=body['preference']['value'],version=body['preference']['version'])
        elif stage=='memory-read':
            assert body['view']['preference']['value']=='concise'
            row.update(value=body['view']['preference']['value'])
        elif stage=='memory-delete':
            assert body['view']=={'status':'absent'}
            row.update(derived_view='absent',retained=body['receipt']['retained'])
        elif stage=='memory-check':
            assert body['active_preferences']=={} and body['source_category']=='source_claim'
            row.update(active_preferences=0,source_origin=body['source_origin'])
        elif stage=='action-status':
            assert body['status']=='executing' and body['grant']['active'] and body['attempts']==1
            row.update(attempts=body['attempts'],persisted_grant=True)
        elif stage=='action-revoke':
            assert not body['grant']['active'] and body['grant']['revision']==2
            row.update(grant_revision=2,active=False)
        elif stage=='action-recover':
            assert body['status']=='succeeded' and body['attempts']==1 and not body['write_authority']
            row.update(attempts=1,write_authority=False)
        elif stage=='action-replay':
            assert body['status']=='denied'
        observations.append(row)
    # Independent persisted effects and control records, not controller self-report.
    with sqlite3.connect(Path(directory)/'provider.sqlite') as db:
        events,invitations=db.execute('SELECT COUNT(*),COALESCE(SUM(invitations),0) FROM events').fetchone()
    with sqlite3.connect(Path(directory)/'actions.sqlite') as db:
        admissions=db.execute('SELECT COUNT(*) FROM grant_admissions').fetchone()[0]
        decisions=db.execute('SELECT COUNT(*) FROM grant_decisions').fetchone()[0]
    with sqlite3.connect(Path(directory)/'checkpoints.sqlite') as db:
        assert historical==db.execute('SELECT id,state FROM tasks ORDER BY id').fetchall()
        assert db.execute("SELECT COUNT(*) FROM review_preferences WHERE principal='reader'").fetchone()[0]==0
        assert db.execute("SELECT COUNT(*) FROM preference_views WHERE principal='reader'").fetchone()[0]==0
    assert (events,invitations,admissions,decisions)==(1,0,1,2)
report={'kind':'retained-security-memory-approval-walkthrough','model_calls':0,'real_external_mutations':0,
        'observations':observations,'persisted_truth':{'events':events,'invitations':invitations,
        'write_admissions':admissions,'grant_decisions':decisions,'historical_tasks_unchanged':True},
        'limitations':'Synthetic source and provider, logical clock, trusted local control plane. '
        'Separate CLI processes demonstrate persistence and a real exit; no live-model or production study.'}
lines=['<!-- Generated by scripts/check_retained_tutorial.py --write; do not edit. -->','',
       '| Reader stage | Recorded local state |','|:--|:--|']
for row in observations:
    lines.append(f"| {row['stage']} | {row['state']} |")
lines += ['',': Retained security, memory and approval walkthrough {#tbl-retained-security tbl-colwidths="[45,55]"}']
for path,expected in {root/'examples/retained-security/observations.json':json.dumps(report,indent=2)+'\n',
                      root/'examples/retained-security/summary.qmd':'\n'.join(lines)+'\n'}.items():
    if args.write:path.write_text(expected)
    assert path.read_text()==expected,f'Retained walkthrough differs: {path}'
print('Retained commands cross process exit, provenance, corrected/deleted views and revoked-action reconciliation')
