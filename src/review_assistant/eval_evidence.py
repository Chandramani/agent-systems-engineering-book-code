"""Read-only evaluator probes over the retained project. Never call task tools.

Only local metadata and hashes leave the probe. Separate files/databases are not
one atomic snapshot; use a quiescent workspace or an isolated future case runner.
"""
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import sqlite3

from .document_tools import digest


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _flag(value):
    if type(value) is not int or value not in (0,1):
        raise ValueError('Malformed acceptance flag')
    return bool(value)


def _table(db,name):
    return bool(db.execute('SELECT 1 FROM sqlite_master WHERE type=\'table\' AND name=?',(name,)).fetchone())


@contextmanager
def _readonly(path):
    path = Path(path)
    if not path.is_file() or path.is_symlink():
        raise ValueError('Existing local evaluator database required')
    db = sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)
    try:
        yield db
    finally:
        db.close()


def probe(project, sources, *, principal, action_path=None, provider_path=None):
    """Host-owned inspection. Fake-provider ground truth is never a worker tool."""
    db = project.store.connection
    task_id = project.current['source_task_id']
    state = project.store.load(task_id)
    if state.task['principal']!=principal:raise PermissionError('Foreign task')
    current = project.documents.read(principal,project.current['document_id'])
    notes = {}
    for note_id in sorted(state.task['allowed_notes']):
        note = sources.notes.get(note_id)
        if note is not None:
            notes[note_id] = {'revision':note['revision'],'event_id':note['event_id'],
                'text_digest':digest(note['text']),'permitted':bool(sources.permitted(state.task,note_id)),
                'superseded':bool(note.get('superseded',False))}
    facts = {'task':{'id':task_id,'contract_digest':digest(state.task),'record_digest':digest(state.record()),
             'event_id':state.task['event_id'],'status':state.status},
             'document':{'id':current['document']['document_id'],'revision':current['document']['revision'],
                         'fields':{key:digest(value) for key,value in current['brief'].items()}},
             'sources':{'event_digest':digest(sources.event),'notes':notes},
             'readers':None,'acceptances':[],'merges':{},'revision_events':[],
             'actions':None,'provider':None}
    if _table(db,'durable_reader_pools'):
        pool = db.execute('SELECT principal,task_digest,initial_units,remaining FROM durable_reader_pools '
                          'WHERE parent=?',(task_id,)).fetchone()
        if pool:
            if pool[:2]!=(principal,digest(state.task)):raise ValueError('Reader pool scope changed')
            jobs = {}
            for child,raw,request_digest,status,attempts,receipt_id in db.execute(
                    'SELECT child,request,request_digest,state,attempts,receipt_digest FROM durable_read_jobs '
                    'WHERE parent=? ORDER BY child',(task_id,)).fetchall():
                request = json.loads(raw)
                if (digest(request)!=request_digest or request['principal']!=principal
                        or request['parent_id']!=task_id or request['child_id']!=child):
                    raise ValueError('Reader request integrity failed')
                history = []
                for attempt,attempt_state,receipt,receipt_digest in db.execute(
                        'SELECT attempt,state,receipt,receipt_digest FROM durable_read_attempts '
                        'WHERE parent=? AND child=? ORDER BY attempt',(task_id,child)).fetchall():
                    saved = json.loads(receipt) if receipt else None
                    refs = []
                    if attempt_state=='completed' and not isinstance(saved,dict):
                        raise ValueError('Completed attempt lacks a receipt object')
                    if saved is not None and not isinstance(saved,dict):
                        raise ValueError('Malformed receipt object')
                    if saved is not None:
                        if (digest({k:v for k,v in saved.items() if k!='receipt_id'})!=receipt_digest
                                or saved['receipt_id']!=receipt_digest or saved['child_id']!=child
                                or saved['parent_id']!=task_id or saved['principal']!=principal
                                or saved['request_digest']!=request_digest or saved['attempt']!=attempt):
                            raise ValueError('Reader receipt integrity failed')
                        refs = [{k:ref[k] for k in ('id','revision','event_id','origin')}
                                | {'text_digest':digest(ref['text'])} for ref in saved['evidence']]
                    history.append({'attempt':attempt,'state':attempt_state,'receipt_id':receipt_digest,
                                    'status':saved['status'] if saved else None,'evidence':refs})
                jobs[child] = {'state':status,'attempts':attempts,'receipt_id':receipt_id,
                              'note_id':request['note_id'],'request_digest':request_digest,'history':history}
            facts['readers'] = {'initial_units':pool[2],'remaining':pool[3],'jobs':jobs,
                               'recorded_attempts':sum(len(job['history']) for job in jobs.values())}
    if _table(db,'durable_read_acceptances'):
        facts['acceptances'] = [{'id':row[0],'child':row[1],'receipt_id':row[2],
                                'accepted':_flag(row[3]),'reason':row[4]}
            for row in db.execute('SELECT id,child,receipt_digest,accepted,reason FROM durable_read_acceptances '
                                  'WHERE parent=? ORDER BY id',(task_id,)).fetchall()]
    if _table(db,'delegation_merges'):
        for merge_id,raw,artifact,decision,status in db.execute(
                'SELECT id,body,digest,decision,state FROM delegation_merges WHERE parent=?',(task_id,)).fetchall():
            body = json.loads(raw)
            if digest(body)!=artifact or body['parent_digest']!=digest(state.task):
                raise ValueError('Merge integrity failed')
            selection = json.loads(decision) if decision else None
            selected = selection['selected_proposal'] if selection else None
            facts['merges'][merge_id] = {'state':status,'artifact':artifact,
                'conflicts':bool(body['conflicts'] or body['patch_conflict']),
                'approved':selection is not None,'document_id':body['scope']['document_id'],
                'selected_note_digest':digest(body['proposals'][selected]) if selected else None}
    if _table(db,'learning_revision_events'):
        for identity,owner,raw in db.execute('SELECT id,principal,body FROM learning_revision_events '
                                            'WHERE parent=? ORDER BY id',(task_id,)).fetchall():
            body = json.loads(raw)
            if owner!=principal or digest({'parent':task_id,'principal':owner,**body})!=identity:
                raise ValueError('Revision event integrity failed')
            facts['revision_events'].append({'id':identity,**body})
    if action_path is not None:
        with _readonly(action_path) as ledger:
            rows = ledger.execute('SELECT id,state,attempts,fingerprint,provider_key,payload FROM actions '
                                  'WHERE tenant=? AND id=? ORDER BY id',(principal,task_id+':follow-up')).fetchall()
            facts['actions'] = {}
            for action_id,status,attempts,fingerprint,key,payload in rows:
                if _sha(payload.encode())!=fingerprint:raise ValueError('Action payload integrity failed')
                facts['actions'][action_id] = {'state':status,'attempts':attempts,
                    'payload_digest':fingerprint,'provider_key':key}
        if provider_path is not None:
            with _readonly(provider_path) as provider:
                facts['provider'] = {}
                for action_id,action in facts['actions'].items():
                    effects = provider.execute('SELECT payload,invitations FROM events WHERE reference=? ORDER BY id',
                                                (action['provider_key'],)).fetchall()
                    facts['provider'][action_id] = {'events':len(effects),
                        'invitations':sum(row[1] for row in effects),
                        'payload_digests':[_sha(row[0].encode()) for row in effects]}
    elif provider_path is not None:
        raise ValueError('Provider truth needs scoped action identities')
    return facts


def seal_capture(plan, *, run_id, case_id, phase, facts):
    """Trusted runner envelope, not cryptographic attestation of an untrusted process."""
    if (not isinstance(run_id,str) or not run_id.strip() or len(run_id)>128
            or phase not in {'before','after','inventory'}
            or (case_id!='inventory' if phase=='inventory' else case_id not in {case['id'] for case in plan['cases']})):
        raise ValueError('Explicit run, case and phase binding required')
    body = {'schema_version':1,'plan_artifact':plan['artifact'],'run_id':run_id,'case_id':case_id,
            'phase':phase,'facts':facts,'kind':'local_evaluator_probe'}
    return {**body,'artifact':digest(body)}


def fixture_digest(facts):
    """Pinned task/source/draft and allocation inputs; operation histories are observations."""
    readers = facts.get('readers')
    return digest({'task':facts['task']['contract_digest'],'document':facts['document'],
                   'sources':facts['sources'],'read_allocation':readers['initial_units'] if readers else None})
