"""Persistent local approval and per-write admission over the frozen fake executor.

Revocation prevents subsequent admissions. It cannot cancel an already admitted
provider call. Neither local grant transactions nor worker leases fence a remote
service. The host authenticates all control-plane callers in this example.
"""
import json
import math
from anton_actions.executor import Executor
from anton_actions.model import DefinitiveNoEffect, canonical
from .actions import CalendarAction
from .document_tools import digest
from .operations_gate import admission_lock, is_paused, OperationsPaused


def _time(value):
    if type(value) not in (int,float) or not math.isfinite(value) or value < 0:
        raise ValueError('Finite nonnegative logical time required')
    return value


class _AdmittedProvider:
    def __init__(self, controller, proposal, now):
        self.controller, self.proposal, self.now = controller, proposal, now
        self.keyed, self.retention = controller.provider.keyed, controller.provider.retention

    def lookup(self, key, now):
        return self.controller.provider.lookup(key,now)

    def create(self, payload, key, now):
        actor = self.controller
        if actor.before_write:
            actor.before_write()
        try:
            actor.admit_write(self.proposal,payload,key,now=now)
        except OperationsPaused:
            raise DefinitiveNoEffect('Workspace paused before create admission')
        if actor.after_admission:
            actor.after_admission()
        return actor.provider.create(payload,key,now)


class DurableCalendarAction(CalendarAction):
    def __init__(self, project, sources, ledger, provider, *, before_write=None, after_admission=None):
        self.project, self.sources, self.ledger, self.provider = project,sources,ledger,provider
        self.before_write, self.after_admission = before_write,after_admission
        self.principal = project.store.load(project.current['source_task_id']).task['principal']
        with ledger.tx() as db:
            db.execute('CREATE TABLE IF NOT EXISTS approval_requests (id TEXT PRIMARY KEY, tenant TEXT, '
                'action_id TEXT, proposal TEXT, fingerprint TEXT, observed_revision INTEGER)')
            db.execute('CREATE TABLE IF NOT EXISTS durable_grants (tenant TEXT, action_id TEXT, proposal TEXT, '
                'fingerprint TEXT, revision INTEGER, expires REAL, active INTEGER, request_id TEXT, '
                'PRIMARY KEY(tenant,action_id))')
            db.execute('CREATE TABLE IF NOT EXISTS grant_decisions (id INTEGER PRIMARY KEY, tenant TEXT, '
                'action_id TEXT, revision INTEGER, decision TEXT, at REAL, request_id TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS grant_admissions (id INTEGER PRIMARY KEY, tenant TEXT, '
                'action_id TEXT, grant_revision INTEGER, attempt INTEGER, at REAL)')

    def grant(self, *args, **kwargs):
        raise ValueError('Use a persisted prepare request and an explicit approve decision')

    def grant_state(self, action_id):
        with self.ledger.tx() as db:
            row = db.execute('SELECT revision,active,expires,fingerprint FROM durable_grants '
                             'WHERE tenant=? AND action_id=?',(self.principal,action_id)).fetchone()
        return {'revision':0,'active':False} if row is None else {
            'revision':row['revision'],'active':bool(row['active']),'expires':row['expires'],
            'fingerprint':row['fingerprint']}

    def prepare(self):
        proposal = self.propose()
        if proposal['principal'] != self.principal:
            raise PermissionError('Proposal principal differs from the retained project')
        with self.ledger.tx() as db:
            row = db.execute('SELECT revision FROM durable_grants WHERE tenant=? AND action_id=?',
                             (self.principal,proposal['action_id'])).fetchone()
            observed = 0 if row is None else row['revision']
            request_id = digest([proposal,observed])
            db.execute('INSERT OR IGNORE INTO approval_requests VALUES (?,?,?,?,?,?)',
                (request_id,self.principal,proposal['action_id'],canonical(proposal),digest(proposal),observed))
        return {'request_id':request_id,'observed_grant_revision':observed,'proposal':proposal}

    def request(self, request_id):
        with self.ledger.tx() as db:
            row = db.execute('SELECT * FROM approval_requests WHERE id=? AND tenant=?',
                             (request_id,self.principal)).fetchone()
        if row is None:
            raise PermissionError('Approval request is outside the caller scope')
        proposal = json.loads(row['proposal'])
        if (digest(proposal) != row['fingerprint'] or proposal['principal'] != self.principal
                or proposal['action_id'] != row['action_id']
                or request_id != digest([proposal,row['observed_revision']])):
            raise ValueError('Stored request does not match its fingerprint')
        return {'request_id':request_id,'observed_grant_revision':row['observed_revision'],'proposal':proposal}

    def approve(self, request_id, *, principal, expires, now):
        # Trusted user-control event; none of these authority fields come from source text.
        _time(now); _time(expires)
        request = self.request(request_id)
        proposal = request['proposal']
        if principal != self.principal or expires <= now or proposal != self.propose():
            raise ValueError('Approval must bind the current exact proposal and principal')
        with self.ledger.tx() as db:
            old = db.execute('SELECT * FROM durable_grants WHERE tenant=? AND action_id=?',
                             (principal,proposal['action_id'])).fetchone()
            revision = 0 if old is None else old['revision']
            if (old and old['active'] and old['request_id']==request_id and old['expires']==expires
                    and old['fingerprint']==digest(proposal)):
                return {'revision':revision,'active':True,'expires':old['expires']}
            if revision != request['observed_grant_revision']:
                raise ValueError('Late approval cannot replace a changed or revoked decision')
            accepted = db.execute('SELECT payload,approval FROM actions WHERE tenant=? AND id=?',
                                  (principal,proposal['action_id'])).fetchone()
            if accepted and (accepted['payload'] != canonical(proposal['payload'])
                             or accepted['approval'] != digest(proposal)):
                raise ValueError('An admitted logical action cannot be retargeted or rebound')
            revision += 1
            db.execute('INSERT INTO durable_grants VALUES (?,?,?,?,?,?,1,?) ON CONFLICT(tenant,action_id) '
                'DO UPDATE SET proposal=excluded.proposal,fingerprint=excluded.fingerprint,revision=excluded.revision,'
                'expires=excluded.expires,active=1,request_id=excluded.request_id',
                (principal,proposal['action_id'],canonical(proposal),digest(proposal),revision,expires,request_id))
            db.execute('INSERT INTO grant_decisions(tenant,action_id,revision,decision,at,request_id) VALUES (?,?,?,?,?,?)',
                       (principal,proposal['action_id'],revision,'approve',now,request_id))
        return {'revision':revision,'active':True,'expires':expires}

    def revoke(self, action_id, *, expected_revision, now):
        _time(now)
        if type(expected_revision) is not int or expected_revision < 1:
            raise ValueError('An observed grant revision is required')
        with self.ledger.tx() as db:
            row = db.execute('SELECT revision,active FROM durable_grants WHERE tenant=? AND action_id=?',
                             (self.principal,action_id)).fetchone()
            if row is None or row['revision'] != expected_revision:
                raise ValueError('Grant changed since revocation was prepared')
            if not row['active']:
                return {'revision':row['revision'],'active':False}
            revision = row['revision'] + 1
            db.execute('UPDATE durable_grants SET active=0,revision=? WHERE tenant=? AND action_id=?',
                       (revision,self.principal,action_id))
            db.execute('INSERT INTO grant_decisions(tenant,action_id,revision,decision,at) VALUES (?,?,?,?,?)',
                       (self.principal,action_id,revision,'revoke',now))
        return {'revision':revision,'active':False}

    def load_proposal(self, action_id):
        with self.ledger.tx() as db:
            row = db.execute('SELECT proposal,fingerprint FROM durable_grants WHERE tenant=? AND action_id=?',
                             (self.principal,action_id)).fetchone()
        if row is None:
            raise PermissionError('No approved proposal in this principal scope')
        proposal = json.loads(row['proposal'])
        if (digest(proposal) != row['fingerprint'] or proposal['principal'] != self.principal
                or proposal['action_id'] != action_id):
            raise ValueError('Stored grant does not match its bound proposal')
        return proposal

    def _permitted(self, proposal, now):
        _time(now)
        state = self.grant_state(proposal['action_id'])
        return bool(proposal['principal']==self.principal and state['active']
                    and now < state['expires'] and state['fingerprint']==digest(proposal))

    def admit_write(self, proposal, payload, key, *, now):
        # Recheck immediately before each provider create, including recovery retries.
        try:
            current = proposal == self.propose()
        except (ValueError,PermissionError,KeyError):
            current = False
        with admission_lock(self.project.store.connection,self.principal), self.ledger.tx() as db:
            grant = db.execute('SELECT * FROM durable_grants WHERE tenant=? AND action_id=?',
                               (self.principal,proposal['action_id'])).fetchone()
            action = db.execute('SELECT * FROM actions WHERE tenant=? AND id=?',
                                (self.principal,proposal['action_id'])).fetchone()
            if (not current or proposal['principal']!=self.principal or not grant or not action
                    or not grant['active'] or now >= grant['expires'] or grant['fingerprint']!=digest(proposal)
                    or grant['fingerprint']!=action['approval']
                    or canonical(payload)!=action['payload'] or payload!=proposal['payload']
                    or key!=action['provider_key'] or action['state'] not in {'executing','reconciling'}):
                raise DefinitiveNoEffect('Write admission denied before provider call; earlier outcome may remain unknown')
            db.execute('INSERT INTO grant_admissions(tenant,action_id,grant_revision,attempt,at) VALUES (?,?,?,?,?)',
                       (self.principal,proposal['action_id'],grant['revision'],action['attempts'],now))
        # Revocation after this committed admission cannot retract an in-flight call.

    def dispatch(self, proposal, *, now, crash_after=False):
        _time(now)
        if is_paused(self.project.store.connection,self.principal):
            return {'state':'paused','reason':'operations_paused'}
        try:
            permitted = self._permitted(proposal,now) and proposal == self.propose()
        except (ValueError,PermissionError,KeyError,TypeError):
            permitted = False
        if not permitted:
            return {'state':'denied','reason':'stale_or_unapproved'}
        state = self.grant_state(proposal['action_id'])
        with admission_lock(self.project.store.connection,self.principal):
            self.ledger.accept(self.principal,proposal['action_id'],'review-1/follow-up',proposal['payload'],
                               state['fingerprint'],state['expires'],now)
        return Executor(self.ledger,_AdmittedProvider(self,proposal,now)).execute(
            self.principal,proposal['action_id'],now,crash_after=crash_after)

    def recover(self, proposal, *, now):
        _time(now)
        # Reads concern the already accepted logical action, not a freshly rebased intent.
        stored = self.load_proposal(proposal['action_id'])
        if stored != proposal:
            raise PermissionError('Recovery must use the original approved proposal')
        row = self.ledger.get(self.principal,proposal['action_id'])
        if row['payload'] != canonical(proposal['payload']):
            raise ValueError('Ledger payload differs from the approved proposal')
        if self._permitted(proposal,now) and not is_paused(self.project.store.connection,self.principal):
            return Executor(self.ledger,_AdmittedProvider(self,proposal,now)).reconcile(
                self.principal,proposal['action_id'],now)
        # Revocation/expiry blocks writes but not this scoped read-only reconciliation.
        action = self.ledger.claim(self.principal,proposal['action_id'],'unknown','reconciling',now)
        if action:
            try:
                matches = self.provider.lookup(action['provider_key'],now)
            except Exception:
                self.ledger.finish(action,'unknown',now,'Read-only lookup unavailable; no write attempted')
            else:
                if len(matches)==1 and matches[0]['payload']==proposal['payload']:
                    self.ledger.finish(action,'succeeded',now,'Read-only evidence confirmed earlier effect',matches[0])
                elif matches:
                    self.ledger.finish(action,'needs_review',now,'Ambiguous read-only evidence; no write attempted')
                else:
                    self.ledger.finish(action,'unknown',now,'No conclusive evidence; write authority unavailable')
        return self.ledger.get(self.principal,proposal['action_id'])
