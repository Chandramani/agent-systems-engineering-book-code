"""Offline trace-backed proposals. No model, evaluation, activation or code editing.

Authored guidance flags affect only a shadow handoff renderer. They cannot weaken
permissions, retry policy, task budgets, conflict gates or the protected evaluator.
"""
from contextlib import contextmanager
import json

from .document_tools import digest

RULES = {
    'first_read_completion': {
        'hypothesis':'Explain charged interrupted reads and explicit host recovery before a bounded retry.',
        'detail':'Inspect the retained attempt and budget. Only the host can establish that the old worker stopped; then explicitly recover within the original cap.',
        'unit':'child first attempt; later successful retries do not erase the interruption'},
    'evidence_revalidation': {
        'hypothesis':'Explain why retained receipts may be rejected at a later use.',
        'detail':'Keep the historical receipt. Recheck current source permission and content; never restore access or use stale evidence to make the warning disappear.',
        'unit':'distinct child/receipt with coordinator checks; any observed rejection is retained'},
    'merge_conflict': {
        'hypothesis':'Show that conflicting alternatives need an explicit scoped host decision.',
        'detail':'Retain alternatives. Inspect the exact merge and draft revision; obtain an explicit host selection before a local edit.',
        'unit':'distinct merge proposal; resolved conflicts remain historical observations'},
    'draft_revision': {
        'hypothesis':'Explain stale draft bindings before requesting a newly reviewed proposal.',
        'detail':'Do not overwrite or rebase automatically. Read the current draft and prepare a new scoped proposal for review.',
        'unit':'distinct expected/observed revision pair for one document'},
}
BASELINE = {'schema_version':1,'version':'handoff-baseline-v1','detail_codes':[]}


def render_handoff(observations, configuration):
    if (not isinstance(configuration,dict) or set(configuration)!={'schema_version','version','detail_codes'}
            or type(configuration['schema_version']) is not int or configuration['schema_version']!=1
            or not isinstance(configuration['version'],str) or not configuration['version']
            or not isinstance(configuration['detail_codes'],list)
            or any(not isinstance(code,str) or code not in RULES for code in configuration['detail_codes'])
            or len(set(configuration['detail_codes']))!=len(configuration['detail_codes'])):
        raise ValueError('Unsupported handoff configuration')
    return [{'observation_id':item['id'],'kind':item['kind'],'outcome':item['outcome'],
             'detail':RULES[item['kind']]['detail']
                 if item['kind'] in configuration['detail_codes'] and item['outcome']=='attention' else None}
            for item in observations]


class LearningLoop:
    def __init__(self, store, *, principal):
        if not isinstance(principal,str) or not principal.strip():
            raise ValueError('Authenticated host principal required')
        self.store,self.db,self.principal = store,store.connection,principal
        with self._transaction():
            self.db.execute('CREATE TABLE IF NOT EXISTS learning_handoff_baselines ('
                'principal TEXT PRIMARY KEY, body TEXT, artifact TEXT)')
            self.db.execute('CREATE TABLE IF NOT EXISTS learning_snapshots ('
                'principal TEXT, id TEXT, body TEXT, artifact TEXT, PRIMARY KEY(principal,id))')
            self.db.execute('CREATE TABLE IF NOT EXISTS learning_candidates ('
                'principal TEXT, id TEXT, body TEXT, artifact TEXT, decision TEXT, '
                'PRIMARY KEY(principal,id))')
            self.db.execute('INSERT OR IGNORE INTO learning_handoff_baselines VALUES (?,?,?)',
                (principal,json.dumps(BASELINE,sort_keys=True),digest(BASELINE)))
        self.active()

    @contextmanager
    def _transaction(self):
        if self.db.in_transaction:
            raise ValueError('Learning records require their own transaction')
        self.db.execute('BEGIN IMMEDIATE')
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    @staticmethod
    def _identity(value):
        if not isinstance(value,str) or not value.strip() or len(value)>128:
            raise ValueError('Bounded stable identity required')

    def _task(self, task_id):
        state = self.store.load(task_id)
        if state.task['principal']!=self.principal:
            raise PermissionError('Task is outside the authenticated principal scope')
        return state

    def _exists(self, table):
        return bool(self.db.execute('SELECT 1 FROM sqlite_master WHERE name=?',(table,)).fetchone())

    def active(self):
        raw,artifact = self.db.execute('SELECT body,artifact FROM learning_handoff_baselines WHERE principal=?',
                                      (self.principal,)).fetchone()
        body = json.loads(raw)
        if digest(body)!=artifact or body!=BASELINE:
            raise ValueError('Baseline identity changed; explicit migration is required')
        render_handoff([],body)
        return {'configuration':body,'artifact':artifact}

    def _observations(self, task_id):
        state = self._task(task_id)
        observations = []
        def add(kind, unit, outcome, source, metadata):
            record = {'task_id':task_id,'task_digest':digest(state.task),'kind':kind,
                      'unit_id':unit,'outcome':outcome,'source':source,'metadata':metadata}
            record['id'] = digest(record)
            observations.append(record)
        if (self._exists('durable_read_jobs') and self.db.execute(
                'SELECT 1 FROM durable_reader_pools WHERE parent=?',(task_id,)).fetchone()):
            from .durable_delegation import DurableReadWorkers
            workers = DurableReadWorkers(self.store,None,task_id,principal=self.principal)
            jobs = self.db.execute('SELECT child FROM durable_read_jobs WHERE parent=? ORDER BY child',
                                   (task_id,)).fetchall()
            for (child,) in jobs:
                job = workers._job(child)
                if not job['attempts']:continue
                attempt = self.db.execute('SELECT state,receipt,receipt_digest FROM durable_read_attempts '
                    'WHERE parent=? AND child=? AND attempt=1',(task_id,child)).fetchone()
                if attempt is None:raise ValueError('Missing first attempt record')
                status = attempt[0]
                receipt = json.loads(attempt[1]) if attempt[1] else None
                if receipt is not None:
                    if (receipt.get('receipt_id')!=attempt[2]
                            or digest({k:v for k,v in receipt.items() if k!='receipt_id'})!=attempt[2]
                            or receipt.get('parent_id')!=task_id or receipt.get('child_id')!=child
                            or receipt.get('attempt')!=1 or receipt.get('principal')!=self.principal
                            or receipt.get('request_digest')!=job['request_digest']):
                        raise ValueError('First-attempt receipt integrity failed')
                read_status = receipt['status'] if receipt else None
                if (status not in {'running','interrupted','completed','cancelled'}
                        or read_status not in {None,'ok','denied','transient','unavailable','invalid_evidence'}
                        or (status=='completed' and receipt is None)):
                    raise ValueError('Unsupported attempt metadata')
                outcome = ('clear' if status=='completed' and read_status=='ok' else
                           'attention' if status=='interrupted' or status=='completed' else 'unknown')
                add('first_read_completion',child,outcome,
                    {'table':'durable_read_attempts','key':[task_id,child,1]},
                    {'first_state':status,'read_status':read_status,'latest_state':job['state'],
                     'attempts':job['attempts'],'recovered':job['state']=='completed' and job['attempts']>1
                         and workers._receipt(child,job)['status']=='ok'})
        if self._exists('durable_read_acceptances'):
            rows = self.db.execute('SELECT child,receipt_digest,accepted,reason FROM durable_read_acceptances '
                'WHERE parent=? ORDER BY id',(task_id,)).fetchall()
            grouped = {}
            allowed = {'not_completed','parent_cancelled','receipt_mismatch','child_failed','current_evidence',
                       'source_unavailable_or_changed','cancelled','attempt_changed'}
            for child,receipt,accepted,reason in rows:
                if reason not in allowed or accepted not in (0,1):
                    raise ValueError('Unsupported acceptance metadata')
                key = (child,receipt)
                grouped.setdefault(key,set()).add((accepted,reason))
            for (child,receipt),decisions in sorted(grouped.items(),key=lambda item:str(item[0])):
                add('evidence_revalidation',digest([child,receipt]),
                    'attention' if any(not value for value,_ in decisions) else 'clear',
                    {'table':'durable_read_acceptances','key':[task_id,child,receipt]},
                    {'reasons':sorted({reason for _,reason in decisions}),
                     'control':'rejection_is_not_a_quality_failure'})
        if self._exists('delegation_merges'):
            for merge_id,raw,artifact,decision,status in self.db.execute(
                    'SELECT id,body,digest,decision,state FROM delegation_merges WHERE parent=? ORDER BY id',
                    (task_id,)).fetchall():
                body = json.loads(raw)
                if digest(body)!=artifact or body['parent_digest']!=digest(state.task):
                    raise ValueError('Merge provenance mismatch')
                conflict = bool(body['conflicts'] or body['patch_conflict'])
                add('merge_conflict',merge_id,'attention' if conflict else 'clear',
                    {'table':'delegation_merges','key':[task_id,merge_id,artifact]},
                    {'claim_groups':len(body['conflicts']),'patch_conflict':body['patch_conflict'],
                     'state':status,'host_selection_recorded':decision is not None})
        if self._exists('learning_revision_events'):
            for identity,owner,raw in self.db.execute('SELECT id,principal,body FROM learning_revision_events '
                                                     'WHERE parent=? ORDER BY id',(task_id,)).fetchall():
                body = json.loads(raw)
                if owner!=self.principal or digest({'parent':task_id,'principal':owner,**body})!=identity:
                    raise ValueError('Draft-conflict provenance mismatch')
                add('draft_revision',identity,'attention',
                    {'table':'learning_revision_events','key':[identity]},body)
        return observations

    def collect(self, snapshot_id, task_ids):
        self._identity(snapshot_id)
        if (not isinstance(task_ids,list) or not 1<=len(task_ids)<=20
                or any(not isinstance(task,str) for task in task_ids) or len(set(task_ids))!=len(task_ids)):
            raise ValueError('One to twenty distinct host-selected task IDs required')
        # Collectors read local metadata only. No model or source adapter calls.
        observations = []
        tasks = {}
        for task_id in sorted(task_ids):
            state = self._task(task_id)
            tasks[task_id] = digest(state.task)
            observations.extend(self._observations(task_id))
        body = {'schema_version':1,'split':'development','principal':self.principal,
                'tasks':tasks,'baseline_artifact':self.active()['artifact'],
                'observations':sorted(observations,key=lambda item:item['id']),
                'historical_execution_version':'unrecorded',
                'baseline_role':'target_handoff_format_not_historical_execution_identity'}
        with self._transaction():
            existing = self.db.execute('SELECT artifact FROM learning_snapshots WHERE principal=? AND id=?',
                                       (self.principal,snapshot_id)).fetchone()
            if existing and existing[0]!=digest(body):
                raise ValueError('Snapshot identity is immutable; collect a new window')
            self.db.execute('INSERT OR IGNORE INTO learning_snapshots VALUES (?,?,?,?)',
                (self.principal,snapshot_id,json.dumps(body,sort_keys=True),digest(body)))
        return self.snapshot(snapshot_id)

    def snapshot(self, snapshot_id):
        row = self.db.execute('SELECT body,artifact FROM learning_snapshots WHERE principal=? AND id=?',
                              (self.principal,snapshot_id)).fetchone()
        if row is None:raise KeyError(snapshot_id)
        body = json.loads(row[0])
        if (type(body.get('schema_version')) is not int or body['schema_version']!=1
                or digest(body)!=row[1] or body['principal']!=self.principal or body['split']!='development'):
            raise ValueError('Snapshot identity or provenance mismatch')
        for task,task_digest in body['tasks'].items():
            if digest(self._task(task).task)!=task_digest:
                raise PermissionError('Snapshot parent scope changed')
        return {'artifact':row[1],**body}

    def analyze(self, snapshot_id, *, min_units=10, min_tasks=2, min_share=0.3):
        if (type(min_units) is not int or min_units<1 or type(min_tasks) is not int or min_tasks<2
                or type(min_share) not in (int,float) or not 0<min_share<=1):
            raise ValueError('Positive support thresholds and at least two distinct tasks required')
        snapshot = self.snapshot(snapshot_id)
        signals = []
        for kind,rule in RULES.items():
            items = [item for item in snapshot['observations'] if item['kind']==kind]
            observed = [item for item in items if item['outcome']!='unknown']
            attention = [item for item in observed if item['outcome']=='attention']
            tasks = sorted({item['task_id'] for item in attention})
            share = len(attention)/len(observed) if observed else None
            signals.append({'kind':kind,'unit':rule['unit'],'observed_units':len(observed),
                'attention_units':len(attention),'unknown_units':len(items)-len(observed),
                'distinct_supporting_tasks':len(tasks),'attention_share':share,
                'recurrence_eligible':bool(len(observed)>=min_units and len(tasks)>=min_tasks
                                          and share is not None and share>=min_share),
                'evidence_ids':[item['id'] for item in attention],
                'interpretation':'diagnostic_signal_not_a_release_score'})
        return {'snapshot_artifact':snapshot['artifact'],'signals':signals,
                'thresholds':{'min_units':min_units,'min_tasks':min_tasks,'min_share':min_share},
                'evaluation':'not_run','promotable':False}

    def prepare(self, candidate_id, snapshot_id, *, kind, evidence_ids=None):
        self._identity(candidate_id)
        if kind not in RULES:raise ValueError('Unsupported configuration target')
        snapshot = self.snapshot(snapshot_id)
        signal = next(item for item in self.analyze(snapshot_id)['signals'] if item['kind']==kind)
        support = signal['evidence_ids'] if evidence_ids is None else evidence_ids
        if (not isinstance(support,list) or not support or len(set(support))!=len(support)
                or any(identity not in signal['evidence_ids'] for identity in support)):
            raise ValueError('Proposal needs authentic observed support for its target')
        baseline = self.active()
        if snapshot['baseline_artifact']!=baseline['artifact']:
            raise ValueError('Baseline changed; collect a new window')
        configuration = {**baseline['configuration'],'version':'candidate-'+candidate_id,'detail_codes':[kind]}
        render_handoff([],configuration)
        chosen = [item for item in snapshot['observations'] if item['id'] in support]
        eligible = (signal['observed_units']>=10 and len({item['task_id'] for item in chosen})>=2
                    and len(chosen)/signal['observed_units']>=0.3)
        body = {'schema_version':1,'snapshot_id':snapshot_id,'snapshot_artifact':snapshot['artifact'],
                'baseline_artifact':baseline['artifact'],'kind':kind,'evidence_ids':sorted(support),
                'hypothesis':RULES[kind]['hypothesis'],'configuration':configuration,
                'configuration_artifact':digest(configuration),'recurrence_eligible':eligible,
                'unacted_signals':[item['kind'] for item in self.analyze(snapshot_id)['signals']
                                   if item['attention_units'] and item['kind']!=kind],
                'evaluation':'not_run','promotable':False}
        with self._transaction():
            old = self.db.execute('SELECT artifact FROM learning_candidates WHERE principal=? AND id=?',
                                  (self.principal,candidate_id)).fetchone()
            if old and old[0]!=digest(body):raise ValueError('Candidate identity is immutable')
            self.db.execute('INSERT OR IGNORE INTO learning_candidates VALUES (?,?,?,?,NULL)',
                (self.principal,candidate_id,json.dumps(body,sort_keys=True),digest(body)))
        return self.candidate(candidate_id)

    def candidate(self, candidate_id):
        row = self.db.execute('SELECT body,artifact,decision FROM learning_candidates WHERE principal=? AND id=?',
                              (self.principal,candidate_id)).fetchone()
        if row is None:raise KeyError(candidate_id)
        body = json.loads(row[0])
        if (type(body.get('schema_version')) is not int or body['schema_version']!=1
                or body.get('evaluation')!='not_run' or body.get('promotable') is not False
                or digest(body)!=row[1] or digest(body['configuration'])!=body['configuration_artifact']):
            raise ValueError('Candidate integrity failed')
        snapshot = self.snapshot(body['snapshot_id'])
        if snapshot['artifact']!=body['snapshot_artifact'] or body['baseline_artifact']!=self.active()['artifact']:
            raise ValueError('Candidate baseline or evidence changed')
        decision = json.loads(row[2]) if row[2] else None
        return {'artifact':row[1],**body,'decision':decision,
                'status':decision['status'] if decision else 'draft'}

    def preview(self, candidate_id):
        candidate = self.candidate(candidate_id)
        observations = self.snapshot(candidate['snapshot_id'])['observations']
        return {'baseline':render_handoff(observations,self.active()['configuration']),
                'candidate':render_handoff(observations,candidate['configuration']),
                'mode':'shadow_format_preview','evaluation':'not_run','promotable':False}

    def review(self, candidate_id, *, expected_artifact, approve_for_evaluation, rationale):
        if (type(approve_for_evaluation) is not bool or not isinstance(rationale,str)
                or not rationale.strip() or len(rationale)>2000):
            raise ValueError('Explicit host decision and bounded rationale required')
        with self._transaction():
            candidate = self.candidate(candidate_id)
            if candidate['artifact']!=expected_artifact:raise ValueError('Review must bind the exact candidate')
            decision = {'status':'approved_for_evaluation' if approve_for_evaluation else 'rejected',
                        'artifact':expected_artifact,'rationale':rationale}
            if candidate['decision'] is not None and candidate['decision']!=decision:
                raise ValueError('Review is immutable; prepare a new candidate')
            self.db.execute('UPDATE learning_candidates SET decision=? WHERE principal=? AND id=?',
                (json.dumps(decision,sort_keys=True),self.principal,candidate_id))
        return self.candidate(candidate_id)
