"""Trusted local operations over the continuing workspace; no evaluation or install API."""
from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3

from .document_tools import digest
from .eval_evidence import probe, _readonly
import hashlib
from .evaluation import Harness
from .operations_gate import compatibility, exists, require_compatible, is_paused

STAGES = ('ops-check','ops-enable','ops-status','ops-pause','ops-block','ops-reconcile','ops-rollback','ops-resume','ops-final')


def inspect_compatibility(directory):
    path = Path(directory)/'checkpoints.sqlite'
    if not path.is_file() or path.is_symlink():raise ValueError('Existing checkpoint required')
    db = sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)
    try:return compatibility(db)
    finally:db.close()


class WorkspaceOperations:
    def __init__(self,project,sources,*,principal,action_path=None,provider_path=None,initialize=True):
        self.project,self.sources,self.principal = project,sources,principal
        self.db = project.store.connection
        self.action_path,self.provider_path = action_path,provider_path
        task = project.store.load(project.current['source_task_id']).task
        if task['principal']!=principal:raise PermissionError('Foreign operations scope')
        require_compatible(self.db)
        if not initialize:
            if not exists(self.db,'workspace_operations') or not self.db.execute(
                    'SELECT 1 FROM workspace_operations WHERE principal=?',(principal,)).fetchone():
                raise ValueError('Enable local operations controls before using this command')
            return
        with self._transaction():
            self.db.execute('CREATE TABLE IF NOT EXISTS workspace_operations ('
                'principal TEXT PRIMARY KEY, schema_version INTEGER, generation INTEGER, paused INTEGER, reason TEXT)')
            self.db.execute('CREATE TABLE IF NOT EXISTS operations_events ('
                'id INTEGER PRIMARY KEY, principal TEXT, generation INTEGER, decision TEXT, reason TEXT)')
            inserted = self.db.execute('INSERT OR IGNORE INTO workspace_operations VALUES (?,1,0,0,?)',
                            (principal,'initial_local_control')).rowcount
            if inserted:self.db.execute('INSERT INTO operations_events(principal,generation,decision,reason) '
                'VALUES (?,0,?,?)',(principal,'enable','host_enabled_local_control'))

    @contextmanager
    def _transaction(self):
        if self.db.in_transaction:raise ValueError('Operations requires its own transaction')
        self.db.execute('BEGIN IMMEDIATE')
        try:
            require_compatible(self.db)
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback();raise

    def control(self):
        require_compatible(self.db)
        row = self.db.execute('SELECT generation,paused,reason FROM workspace_operations WHERE principal=?',
                              (self.principal,)).fetchone()
        return {'generation':row[0],'paused':bool(row[1]),'reason':row[2]}

    def _release(self):
        # The preserved release slot predates tenant scoping and belongs to the fixed reader fixture.
        if self.principal!='reader' or not exists(self.db,'review_release'):return None
        row = self.db.execute('SELECT current,previous,paused FROM review_release WHERE slot=1').fetchone()
        if row is None:return None
        current,previous = json.loads(row[0]),json.loads(row[1]) if row[1] else None
        for value in (current,previous):
            if value is not None and (set(value)!={'version','pin_required'} or not isinstance(value['version'],str)
                    or type(value['pin_required']) is not bool):raise ValueError('Unsupported release configuration')
        return {'current_artifact':Harness(**current).artifact,
                'previous_artifact':Harness(**previous).artifact if previous else None,'paused':bool(row[2])}

    def inventory(self):
        facts = probe(self.project,self.sources,principal=self.principal,
                      action_path=self.action_path,provider_path=self.provider_path)
        tasks = []
        for task_id,raw in self.db.execute('SELECT id,state FROM tasks ORDER BY id'):
            state = json.loads(raw)
            if state['task']['principal']==self.principal:
                pending = state.get('pending')
                tasks.append({'id':task_id,'state':state['status'],'pending_phase':pending.get('phase') if pending else None,
                    'uncertain_draft':bool(pending and pending.get('proposal',{}).get('tool')=='draft_brief')})
        candidates = []
        if exists(self.db,'learning_candidates'):
            for identity,raw,artifact,decision in self.db.execute(
                    'SELECT id,body,artifact,decision FROM learning_candidates WHERE principal=? ORDER BY id',
                    (self.principal,)):
                body = json.loads(raw)
                if digest(body)!=artifact or body.get('promotable') is not False:
                    raise ValueError('Candidate metadata integrity failed')
                reviewed = json.loads(decision) if decision else None
                candidates.append({'id':identity,'artifact':artifact,'status':reviewed['status'] if reviewed else 'draft',
                                   'evaluation':body['evaluation'],'active':False})
        plans = []
        if exists(self.db,'review_eval_plans'):
            from .eval_contracts import validate_plan
            for identity,raw in self.db.execute('SELECT id,body FROM review_eval_plans WHERE principal=? ORDER BY id',
                                                (self.principal,)):
                plan = validate_plan(json.loads(raw))
                plans.append({'id':identity,'planned_cases':len(plan['cases']),'execution':'not_run',
                              'meaning':'preparation_only_no_result_store'})
        readers = facts['readers']
        owned_tasks = {task['id'] for task in tasks}
        children = []
        if exists(self.db,'durable_read_jobs'):
            children = [{'task_id':parent,'id':identity,'state':state,'attempts':attempts}
                for parent,identity,state,attempts in self.db.execute(
                    'SELECT parent,child,state,attempts FROM durable_read_jobs ORDER BY parent,child')
                if parent in owned_tasks]
        historical_interruptions = 0
        if exists(self.db,'durable_read_attempts'):
            historical_interruptions = sum(parent in owned_tasks for (parent,) in self.db.execute(
                "SELECT parent FROM durable_read_attempts WHERE state='interrupted'"))
        actions = []
        if self.action_path is not None:
            with _readonly(self.action_path) as ledger:
                for identity,state,payload,fingerprint,key in ledger.execute(
                        'SELECT id,state,payload,fingerprint,provider_key FROM actions WHERE tenant=? ORDER BY id',
                        (self.principal,)):
                    if state not in {'prepared','executing','unknown','reconciling','needs_review','succeeded','rejected'}:
                        raise ValueError('Unsupported action state; inspect with compatible code')
                    if hashlib.sha256(payload.encode()).hexdigest()!=fingerprint:
                        raise ValueError('Action payload integrity failed')
                    actions.append({'id':identity,'state':state,'payload_digest':fingerprint,'provider_key':key})
        merges = []
        if exists(self.db,'delegation_merges'):
            for parent,identity,raw,artifact,state in self.db.execute(
                    'SELECT parent,id,body,digest,state FROM delegation_merges ORDER BY parent,id'):
                if parent not in owned_tasks:continue
                body = json.loads(raw)
                if state not in {'pending','approved','dispatching','unknown','confirmed','rejected'}:
                    raise ValueError('Unsupported merge state; inspect with compatible code')
                if (digest(body)!=artifact or body['parent_digest']!=digest(self.project.store.load(parent).task)
                        or body['scope']['principal']!=self.principal):
                    raise ValueError('Owned merge provenance changed')
                merges.append({'task_id':parent,'id':identity,'state':state,
                               'alternatives_retained':bool(body['conflicts'] or body['patch_conflict'])})
        unresolved = [action['id'] for action in actions if action['state'] in {'executing','unknown','reconciling','needs_review'}]
        uncertain_merges = [{'task_id':merge['task_id'],'id':merge['id']} for merge in merges
                            if merge['state'] in {'dispatching','unknown'}]
        return {'task_id':facts['task']['id'],'historical_task_digest':facts['task']['record_digest'],
                'document_revision':facts['document']['revision'],'tasks':tasks,'children':children,
                'pending_children':[child['id'] for child in children if child['state'] in {'prepared','running','interrupted'}],
                'remaining_read_units':readers['remaining'] if readers else None,
                'historical_interrupted_attempts':historical_interruptions,'merges':merges,
                'uncertain_merge_writes':uncertain_merges,'actions':actions,'unresolved_actions':unresolved,
                'action_observation':'available' if facts['actions'] is not None else 'unavailable',
                'evaluation_plans':plans,'inactive_candidates':candidates,'release':self._release(),
                'automatic_evaluation':False,'automatic_promotion':False}

    def status(self):
        inventory = self.inventory()
        return {'control':self.control(),'effective_paused':is_paused(self.db,self.principal),'inventory':inventory,'inventory_digest':digest(inventory),
                'compatibility':require_compatible(self.db),'scope':'local retained controls; no production health claim'}

    @staticmethod
    def _reason(reason):
        if not isinstance(reason,str) or not reason.strip() or len(reason)>1000:raise ValueError('Bounded host reason required')

    def _generation(self,expected):
        if type(expected) is not int or self.control()['generation']!=expected:
            raise ValueError('Operations generation changed; inspect before deciding')

    def _decision(self,paused,reason,decision):
        self.db.execute('UPDATE workspace_operations SET generation=generation+1,paused=?,reason=? WHERE principal=?',
                        (int(paused),reason,self.principal))
        generation = self.control()['generation']
        self.db.execute('INSERT INTO operations_events(principal,generation,decision,reason) VALUES (?,?,?,?)',
                        (self.principal,generation,decision,reason))

    def pause(self,*,expected_generation,reason):
        self._reason(reason)
        with self._transaction():
            self._generation(expected_generation)
            release = self._release()
            changed = not self.control()['paused'] or bool(release and not release['paused'])
            if release:self.db.execute('UPDATE review_release SET paused=1 WHERE slot=1')
            if changed:self._decision(True,reason,'pause')
        return self.status()

    def resume(self,*,expected_generation,expected_inventory,reason):
        self._reason(reason)
        with self._transaction():
            self._generation(expected_generation)
            inventory = self.inventory()
            if digest(inventory)!=expected_inventory:raise ValueError('Workspace changed since inspection')
            if (inventory['action_observation']=='unavailable' or inventory['unresolved_actions']
                    or inventory['uncertain_merge_writes'] or any(task['uncertain_draft'] for task in inventory['tasks'])):
                raise PermissionError('Inspect unresolved or unobserved effects before resuming')
            if inventory['release']:
                self.db.execute('UPDATE review_release SET paused=0 WHERE slot=1')
            if self.control()['paused'] or bool(inventory['release'] and inventory['release']['paused']):
                self._decision(False,reason,'resume')
        return self.status()

    def rollback(self,*,expected_generation,expected_current,expected_previous,reason):
        self._reason(reason)
        with self._transaction():
            self._generation(expected_generation)
            if not self.control()['paused']:raise PermissionError('Pause before rollback')
            release = self._release()
            if release is None or release['previous_artifact'] is None:
                self.db.execute('INSERT INTO operations_events(principal,generation,decision,reason) VALUES (?,?,?,?)',
                    (self.principal,self.control()['generation'],'rollback_unavailable',reason))
                return {'status':'unavailable','reason':'no_retained_previous_release','paused':True}
            if (release['current_artifact']!=expected_current or release['previous_artifact']!=expected_previous):
                raise ValueError('Rollback must bind inspected current and previous artifacts')
            self.db.execute('UPDATE review_release SET current=previous,previous=NULL,paused=1 WHERE slot=1')
            self._decision(True,reason,'rollback_existing_release')
        return {'status':'rolled_back','control':self.control(),'release':self._release()}


def continue_operations(directory,stage):
    if stage=='ops-check':
        result = inspect_compatibility(directory)
        return {'stage':stage,'task_id':'review-1','result':{'status':'compatible' if result['compatible'] else 'blocked',**result}}
    from .tutorial import load_sources
    from .workspace import open_project
    for name in ('actions.sqlite','provider.sqlite'):
        path = Path(directory)/name
        if not path.is_file() or path.is_symlink():
            raise ValueError('Continue through retained action stages; existing operations databases required')
    sources = load_sources(directory)
    with open_project(directory) as project:
        historical = project.store.load('review-1').record()
        operations = WorkspaceOperations(project,sources,principal='reader',
            action_path=Path(directory)/'actions.sqlite',provider_path=Path(directory)/'provider.sqlite',
            initialize=stage=='ops-enable')
        if stage=='ops-enable':
            result = {'status':'enabled',**operations.status()}
        elif stage in {'ops-status','ops-final'}:
            result = {'status':'inspected',**operations.status()}
        elif stage=='ops-pause':
            result = {'status':'paused',**operations.pause(expected_generation=operations.control()['generation'],
                       reason='Offline incident rehearsal; preserve existing work')}
        elif stage=='ops-block':
            from .contracts import Task
            from .operations_gate import OperationsPaused
            from .durable_delegation import DurableReadWorkers
            denied = []
            try:project.store.create(Task(task_id='review-1/ops-blocked'),'state_aware')
            except OperationsPaused:denied.append('new_task')
            workers = DurableReadWorkers(project.store,sources,'review-1',principal='reader')
            try:workers.prepare('review-1/ops-blocked-reader','primary')
            except OperationsPaused:denied.append('new_reader')
            scope = project.documents.bind('reader','review-1','An operational write must be blocked.')
            response = project.documents.replace_note(scope,{'document_id':scope.document_id,
                'expected_revision':scope.expected_revision,'editor_note':scope.desired_note})
            if response['status']=='paused':denied.append('draft_edit')
            result = {'status':'blocked','blocked':denied}
        elif stage=='ops-reconcile':
            from anton_actions.ledger import Ledger
            from anton_actions.provider import FakeCalendar
            from .durable_actions import DurableCalendarAction
            for name in ('actions.sqlite','provider.sqlite'):
                path = Path(directory)/name
                if not path.is_file() or path.is_symlink():raise ValueError('Existing reconciliation databases required')
            provider = FakeCalendar(Path(directory)/'provider.sqlite')
            actor = DurableCalendarAction(project,sources,Ledger(Path(directory)/'actions.sqlite'),provider)
            row = actor.recover(actor.load_proposal('review-1:follow-up'),now=22)
            result = {'status':row['state'],'provider_creates':provider.calls,
                      'meaning':'existing outcome inspected; no new logical action'}
        elif stage=='ops-rollback':
            release = operations.status()['inventory']['release']
            result = operations.rollback(expected_generation=operations.control()['generation'],
                expected_current=release['current_artifact'] if release else None,
                expected_previous=release['previous_artifact'] if release else None,
                reason='Restore only a retained compatible release; never activate an unevaluated candidate')
        elif stage=='ops-resume':
            inspected = operations.status()
            result = {'status':'admission_open',**operations.resume(expected_generation=inspected['control']['generation'],
                expected_inventory=inspected['inventory_digest'],reason='Offline host reviewed existing confirmed effects')}
        else:raise ValueError('Unknown operations stage')
        return {'stage':stage,'task_id':'review-1','result':result,
                'historical_task_unchanged':project.store.load('review-1').record()==historical,
                'document':project.documents.describe('reader',project.current['document_id'])}
