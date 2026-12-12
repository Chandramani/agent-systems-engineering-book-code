"""Durable, bounded local read delegation. No model, remote scheduler or write tools.

A receipt and job completion commit atomically in the task Store. A read and that
transaction cannot be atomic: interrupted work retains its charge and needs an
explicit bounded retry. Claim tokens fence late local result publication, not
remote execution. Parent identity and original execution history remain intact.
"""
from contextlib import contextmanager
import json
import uuid

from .document_tools import digest
from .operations_gate import admit

JOB_FIELDS = ('request','request_digest','state','attempts','token','receipt_digest')


class DurableReadWorkers:
    def __init__(self, store, sources, task_id, *, principal, units=None):
        self.store, self.sources, self.task_id, self.principal = store,sources,task_id,principal
        self.db = store.connection
        state = store.load(task_id)
        if state.task['principal'] != principal:
            raise PermissionError('Parent task is outside the authenticated caller scope')
        if units is not None and (type(units) is not int or units < 0):
            raise ValueError('A nonnegative integer allocation is required')
        self.task_digest = digest(state.task)
        with self._transaction():
            self.db.execute('CREATE TABLE IF NOT EXISTS durable_reader_pools (parent TEXT PRIMARY KEY, '
                'principal TEXT, task_digest TEXT, initial_units INTEGER, remaining INTEGER, '
                'CHECK(initial_units>=0 AND remaining>=0 AND remaining<=initial_units))')
            self.db.execute('CREATE TABLE IF NOT EXISTS durable_read_jobs (parent TEXT, child TEXT, '
                'request TEXT, request_digest TEXT, state TEXT, attempts INTEGER, token TEXT, '
                'receipt_digest TEXT, PRIMARY KEY(parent,child))')
            self.db.execute('CREATE TABLE IF NOT EXISTS durable_read_attempts (parent TEXT, child TEXT, '
                'attempt INTEGER, token TEXT, state TEXT, receipt TEXT, receipt_digest TEXT, '
                'PRIMARY KEY(parent,child,attempt))')
            self.db.execute('CREATE TABLE IF NOT EXISTS durable_read_acceptances (id INTEGER PRIMARY KEY, '
                'parent TEXT, child TEXT, receipt_digest TEXT, accepted INTEGER, reason TEXT)')
            pool = self._pool(optional=True)
            if pool is None:
                admit(self.db,self.principal)
                if self.db.execute("SELECT 1 FROM sqlite_master WHERE name='worker_budgets'").fetchone():
                    if self.db.execute('SELECT 1 FROM worker_budgets WHERE task=?',(task_id,)).fetchone():
                        raise ValueError('Legacy reader allocation exists; explicit migration is required')
                initial = 4 if units is None else units
                self.db.execute('INSERT INTO durable_reader_pools VALUES (?,?,?,?,?)',
                                (task_id,principal,self.task_digest,initial,initial))
            else:
                self._check_pool(pool)
                if units is not None and units != pool[2]:
                    raise ValueError('A reopened delegation cannot reset its allocation')

    @contextmanager
    def _transaction(self):
        if self.db.in_transaction:
            raise ValueError('Delegation requires its own admission transaction')
        self.db.execute('BEGIN IMMEDIATE')
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def _pool(self, optional=False):
        row = self.db.execute('SELECT principal,task_digest,initial_units,remaining '
                              'FROM durable_reader_pools WHERE parent=?',(self.task_id,)).fetchone()
        if row is None and not optional:
            raise ValueError('No delegation allocation')
        return row

    def _check_pool(self, pool=None):
        pool = self._pool() if pool is None else pool
        state = self.store.load(self.task_id)
        if (pool[0] != self.principal or state.task['principal'] != self.principal
                or pool[1] != self.task_digest or digest(state.task) != self.task_digest):
            raise PermissionError('Parent identity or accepted scope changed')
        return state

    @property
    def remaining(self):
        self._check_pool()
        return self._pool()[3]

    def _job(self, child_id):
        self._check_pool()
        row = self.db.execute('SELECT request,request_digest,state,attempts,token,receipt_digest '
                              'FROM durable_read_jobs WHERE parent=? AND child=?',(self.task_id,child_id)).fetchone()
        if row is None:
            raise KeyError(child_id)
        job = dict(zip(JOB_FIELDS,row))
        request = json.loads(job['request'])
        task = self.store.load(self.task_id).task
        required = {'schema_version','parent_id','child_id','principal','event_id','note_id','capabilities','max_attempts'}
        if (not isinstance(request,dict) or set(request)!=required
                or type(request.get('schema_version')) is not int or request['schema_version']!=1
                or type(request.get('max_attempts')) is not int or not 1<=request['max_attempts']<=20
                or digest(request) != job['request_digest'] or request['principal'] != self.principal
                or request['parent_id'] != self.task_id or request['child_id'] != child_id
                or request['event_id'] != task['event_id'] or request['note_id'] not in task['allowed_notes']
                or request['capabilities'] != ['read_notes']):
            raise ValueError('Stored child inputs do not match the accepted parent scope')
        if (job['state'] not in {'prepared','running','interrupted','completed','cancelled'}
                or type(job['attempts']) is not int or not 0<=job['attempts']<=request['max_attempts']
                or (job['state']=='prepared' and job['attempts']!=0)
                or (job['state'] in {'running','interrupted','completed'} and job['attempts']<1)
                or (job['state']=='running' and not isinstance(job['token'],str))):
            raise ValueError('Stored child execution state is invalid')
        job['request'] = request
        return job

    def prepare(self, child_id, note_id, *, max_attempts=2, capabilities=('read_notes',)):
        state = self._check_pool()
        if state.cancel_requested or state.status=='cancelled':
            raise PermissionError('Cancelled parent cannot admit new children')
        if not isinstance(child_id,str) or not child_id.strip() or len(child_id)>128:
            raise ValueError('Bounded stable child identity required')
        if (not isinstance(capabilities,(tuple,list)) or tuple(capabilities)!=('read_notes',)
                or not isinstance(note_id,str) or note_id not in state.task['allowed_notes']):
            raise PermissionError('Child must request an allowed read-only capability')
        if type(max_attempts) is not int or not 1 <= max_attempts <= 20:
            raise ValueError('Child attempt cap must be between one and twenty')
        request = {'schema_version':1,'parent_id':self.task_id,'child_id':child_id,'principal':self.principal,
                   'event_id':state.task['event_id'],'note_id':note_id,'capabilities':['read_notes'],
                   'max_attempts':max_attempts}
        with self._transaction():
            admit(self.db,self.principal)
            old = self.db.execute('SELECT request_digest FROM durable_read_jobs WHERE parent=? AND child=?',
                                  (self.task_id,child_id)).fetchone()
            if old and old[0] != digest(request):
                raise ValueError('Existing child inputs and attempt cap are immutable')
            self.db.execute('INSERT OR IGNORE INTO durable_read_jobs VALUES (?,?,?,?,\'prepared\',0,NULL,NULL)',
                            (self.task_id,child_id,json.dumps(request,sort_keys=True),digest(request)))
        return self.inspect(child_id)

    def inspect(self, child_id):
        job = self._job(child_id)
        return {'child_id':child_id,'parent_id':self.task_id,'state':job['state'],
                'note_id':job['request']['note_id'],'attempts':job['attempts'],
                'max_attempts':job['request']['max_attempts'],'remaining_units':self.remaining,
                'receipt_id':job['receipt_digest']}

    def _receipt(self, child_id, job):
        row = self.db.execute('SELECT receipt,receipt_digest,state FROM durable_read_attempts '
                              'WHERE parent=? AND child=? AND attempt=?',
                              (self.task_id,child_id,job['attempts'])).fetchone()
        if row is None or row[0] is None or row[2]!='completed':
            raise ValueError('Completed job has no durable result receipt')
        receipt = json.loads(row[0])
        if not isinstance(receipt,dict):
            raise ValueError('Stored receipt must be an object')
        content = {key:value for key,value in receipt.items() if key!='receipt_id'}
        required = {'schema_version','parent_id','child_id','principal','request_digest','attempt','status','evidence','receipt_id'}
        if (set(receipt)!=required or type(receipt.get('schema_version')) is not int
                or receipt['schema_version']!=1
                or receipt.get('parent_id')!=self.task_id or receipt.get('child_id')!=child_id
                or receipt.get('principal')!=self.principal or type(receipt.get('attempt')) is not int
                or receipt.get('status') not in {'ok','denied','transient','unavailable','invalid_evidence'}
                or not isinstance(receipt.get('evidence'),list)
                or digest(content)!=row[1] or receipt.get('receipt_id')!=row[1]
                or row[1]!=job['receipt_digest'] or receipt.get('request_digest')!=job['request_digest']
                or receipt.get('attempt')!=job['attempts']):
            raise ValueError('Stored receipt does not match the completed attempt')
        if receipt['status']=='ok':
            if len(receipt['evidence'])!=1:
                raise ValueError('A successful reader receipt requires one source record')
            ref = receipt['evidence'][0]
            if (not isinstance(ref,dict) or set(ref)!={'id','revision','event_id','origin','text'}
                    or ref['id']!=job['request']['note_id'] or ref['event_id']!=job['request']['event_id']
                    or ref['origin']!='external_source' or type(ref['revision']) is not int
                    or ref['revision']<1 or not isinstance(ref['text'],str)):
                raise ValueError('Receipt evidence exceeds the admitted read')
        elif receipt['evidence']:
            raise ValueError('A failed read cannot supply accepted evidence')
        return receipt

    def _cached(self, child_id, job):
        receipt = self._receipt(child_id,job)
        task = self.store.load(self.task_id).task
        note = self.sources.notes.get(job['request']['note_id'],{})
        if receipt['evidence'] and (not self.sources.permitted(task,job['request']['note_id'])
                or note.get('event_id')!=task['event_id'] or note.get('superseded',False)
                or self.sources.event['tenant']!=self.principal or self.sources.event['id']!=task['event_id']):
            return {'status':'denied','reused':True,'receipt_id':receipt['receipt_id'],
                    'remaining_units':self.remaining}
        return {'status':'completed','reused':True,'freshness':'unchecked','receipt':receipt,
                'remaining_units':self.remaining}

    def run(self, child_id, *, before_read=None, after_read=None, after_persist=None):
        return self._execute(child_id,False,None,before_read,after_read,after_persist)

    def retry(self, child_id, *, expected_attempt, before_read=None, after_read=None, after_persist=None):
        if type(expected_attempt) is not int or expected_attempt < 1:
            raise ValueError('The inspected interrupted attempt is required')
        return self._execute(child_id,True,expected_attempt,before_read,after_read,after_persist)

    def _execute(self, child_id, retry, expected, before_read, after_read, after_persist):
        with self._transaction():
            job = self._job(child_id)
            parent = self._check_pool()
            if parent.cancel_requested or parent.status=='cancelled':
                return {'status':'parent_cancelled','remaining_units':self.remaining}
            if retry:
                eligible = job['state']=='interrupted'
                if job['state']=='completed':
                    eligible = self._receipt(child_id,job)['status'] in {'transient','unavailable'}
                if not eligible or job['attempts']!=expected:
                    raise ValueError('Retry must bind an inspected interrupted or failed read')
            elif job['state']=='completed':
                return self._cached(child_id,job)
            elif job['state']!='prepared':
                return {'status':job['state'],'remaining_units':self.remaining}
            admit(self.db,self.principal)
            if job['attempts'] >= job['request']['max_attempts']:
                return {'status':'attempt_limit','remaining_units':self.remaining}
            if not self.db.execute('UPDATE durable_reader_pools SET remaining=remaining-1 '
                'WHERE parent=? AND remaining>=1',(self.task_id,)).rowcount:
                return {'status':'budget_exhausted','remaining_units':self.remaining}
            attempt,token = job['attempts']+1,uuid.uuid4().hex
            self.db.execute('UPDATE durable_read_jobs SET state=\'running\',attempts=?,token=?,receipt_digest=NULL '
                            'WHERE parent=? AND child=?',(attempt,token,self.task_id,child_id))
            self.db.execute('INSERT INTO durable_read_attempts VALUES (?,?,?,?,\'running\',NULL,NULL)',
                            (self.task_id,child_id,attempt,token))
        if before_read:before_read()
        with self._transaction():
            active = self._job(child_id)
            parent = self._check_pool()
            if parent.cancel_requested or parent.status=='cancelled':
                return {'status':'parent_cancelled','remaining_units':self.remaining}
            if active['state']!='running' or active['token']!=token:
                return {'status':'superseded','remaining_units':self.remaining}
        evidence = []
        try:
            task = self._check_pool().task
            result = self.sources.call(task,'read_notes',{'note_id':job['request']['note_id']})
            status = result.get('status','unavailable')
            if status=='ok':
                note = result['notes']
                if (note.get('id')!=job['request']['note_id'] or note.get('tenant')!=self.principal
                        or note.get('event_id')!=job['request']['event_id'] or type(note.get('revision')) is not int
                        or note['revision']<1 or not isinstance(note.get('text'),str) or note.get('superseded',False)):
                    status = 'invalid_evidence'
                else:
                    evidence = [{'id':note['id'],'revision':note['revision'],'event_id':note['event_id'],
                                 'origin':'external_source','text':note['text']}]
            elif status not in {'denied','transient','unavailable'}:
                status = 'unavailable'
        except Exception:
            status = 'unavailable'
        receipt = {'schema_version':1,'parent_id':self.task_id,'child_id':child_id,'principal':self.principal,
                   'request_digest':job['request_digest'],'attempt':attempt,'status':status,'evidence':evidence}
        receipt['receipt_id'] = digest(receipt)
        if after_read:after_read()
        with self._transaction():
            current = self._job(child_id)
            if current['state']!='running' or current['token']!=token or current['attempts']!=attempt:
                return {'status':'superseded','remaining_units':self.remaining}
            self.db.execute('UPDATE durable_read_attempts SET state=\'completed\',receipt=?,receipt_digest=? '
                'WHERE parent=? AND child=? AND attempt=? AND token=?',
                (json.dumps(receipt,sort_keys=True),receipt['receipt_id'],self.task_id,child_id,attempt,token))
            self.db.execute('UPDATE durable_read_jobs SET state=\'completed\',token=NULL,receipt_digest=? '
                'WHERE parent=? AND child=?',(receipt['receipt_id'],self.task_id,child_id))
        if after_persist:after_persist()
        return {'status':'completed','reused':False,'freshness':'unchecked','receipt':receipt,
                'remaining_units':self.remaining}

    def interrupt(self, child_id, *, expected_attempt, old_worker_stopped):
        # This assertion belongs to trusted host control; it is not remote-death detection.
        if old_worker_stopped is not True or type(expected_attempt) is not int:
            raise ValueError('Explicit stopped-worker evidence and inspected attempt required')
        with self._transaction():
            job = self._job(child_id)
            if job['state']!='running' or job['attempts']!=expected_attempt:
                raise ValueError('Running attempt changed; inspect before recovery')
            self.db.execute('UPDATE durable_read_attempts SET state=\'interrupted\' '
                            'WHERE parent=? AND child=? AND attempt=?',
                            (self.task_id,child_id,expected_attempt))
            self.db.execute('UPDATE durable_read_jobs SET state=\'interrupted\',token=NULL '
                            'WHERE parent=? AND child=?',(self.task_id,child_id))
        return self.inspect(child_id)

    def cancel(self, child_id):
        with self._transaction():
            job = self._job(child_id)
            if job['state']=='running':
                self.db.execute('UPDATE durable_read_attempts SET state=\'cancelled\' '
                    'WHERE parent=? AND child=? AND attempt=?',(self.task_id,child_id,job['attempts']))
            self.db.execute('UPDATE durable_read_jobs SET state=\'cancelled\',token=NULL '
                            'WHERE parent=? AND child=?',(self.task_id,child_id))
        return self.inspect(child_id)

    def accept(self, child_id, receipt=None):
        job = self._job(child_id)
        candidate = receipt
        stored = self._receipt(child_id,job) if job['state']=='completed' else None
        reason = 'not_completed'
        accepted = False
        parent = self._check_pool()
        parent_cancelled = parent.cancel_requested or parent.status=='cancelled'
        if parent_cancelled:
            reason = 'parent_cancelled'
        if stored is not None and not parent_cancelled:
            candidate = stored if candidate is None else candidate
            try:
                authentic = isinstance(candidate,dict) and digest(candidate)==digest(stored)
            except (TypeError,ValueError):
                authentic = False
            if not authentic:
                reason = 'receipt_mismatch'
            elif stored['status']!='ok' or len(stored['evidence'])!=1:
                reason = 'child_failed'
            else:
                ref = stored['evidence'][0]
                task = self.store.load(self.task_id).task
                try:
                    observed = self.sources.call(task,'read_notes',{'note_id':job['request']['note_id']})
                    note = observed.get('notes',{})
                    accepted = (observed.get('status')=='ok' and type(note.get('revision')) is int
                        and note['revision']>0 and ref['id']==note.get('id')
                        and ref['revision']==note.get('revision') and ref['text']==note.get('text')
                        and ref['event_id']==note.get('event_id')==task['event_id']
                        and note.get('tenant')==self.principal and not note.get('superseded',False))
                except Exception:
                    accepted = False
                reason = 'current_evidence' if accepted else 'source_unavailable_or_changed'
        with self._transaction():
            current = self._job(child_id)
            parent = self._check_pool()
            if parent.cancel_requested or parent.status=='cancelled':
                accepted,reason = False,'parent_cancelled'
            elif current['state']!='completed' or current['receipt_digest']!=job['receipt_digest']:
                accepted,reason = False,('cancelled' if current['state']=='cancelled' else 'attempt_changed')
            self.db.execute('INSERT INTO durable_read_acceptances(parent,child,receipt_digest,accepted,reason) '
                            'VALUES (?,?,?,?,?)',(self.task_id,child_id,job['receipt_digest'],int(accepted),reason))
        result = {'accepted':bool(accepted),'reason':reason,'receipt_id':job['receipt_digest']}
        if accepted:result['evidence'] = stored['evidence']
        return result
