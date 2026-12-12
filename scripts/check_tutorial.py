"""Run the actual continuation commands printed in the first six chapters, in fresh CLI sessions."""
import argparse
import json
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile

root = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--write',action='store_true')
args = parser.parse_args()
commands=[]
for name in ('foundations','loops','tool-contracts','verification','context-engineering','retrieval'):
    text=(root/'chapters'/f'{name}.qmd').read_text()
    for block in re.findall(r'```bash\n(.*?)```',text,re.S):
        flattened=block.replace('\\\n',' ')
        for line in flattened.splitlines():
            if line.startswith('python -m review_assistant tutorial '):
                command=shlex.split(line)
                assert command[3:]==['tutorial','--workspace','/tmp/review-project','--stage',command[-1]]
                commands.append(command)
assert [c[-1] for c in commands]==['foundations','draft','tools','reschedule','verification','context','retrieval']
with tempfile.TemporaryDirectory() as directory:
    observations=[]
    for command in commands:
        command[0]=sys.executable
        command[5]=directory
        process=subprocess.run(command,cwd=root,capture_output=True,text=True,check=True)
        result=json.loads(process.stdout)
        body=result.get('result',{})
        row={'stage':command[-1],'status':result.get('status',body.get('status')),
             'task_id':result['task_id']}
        for key in ('artifact_writes_this_run','historical_artifact_unchanged'):
            if key in result:row[key]=result[key]
        if command[-1]=='verification':
            assert body['factual']['status']=='accepted' and body['factual']['repairs']==1
            row['factual_attempts']=body['factual']['repairs']
        if command[-1]=='context':
            assert body['capsule']['event_observation']['revision']==2
            assert body['capsule']['current_document']['revision']==result['document']['revision']
            row['current_event_revision']=2
        observations.append(row)
    assert observations[0]['artifact_writes_this_run']==0 and observations[1]['artifact_writes_this_run']==1
    assert all(x['historical_artifact_unchanged'] for x in observations[2:])
report={'kind':'first-six-chapters-retained-cli','model_calls':0,'real_external_mutations':0,
        'observations':observations,'limitations':'Synthetic source snapshot; each printed continuation command runs '
        'in a separate process against one temporary workspace. This verifies tutorial continuity, not live reasoning.'}
path=root/'evaluations/tutorial/results.json'
expected=json.dumps(report,indent=2)+'\n'
if args.write:
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(expected)
assert path.read_text()==expected,'Tutorial observations differ; regenerate after inspecting the change'
print('Seven printed continuation commands pass across separate sessions in one workspace')
