"""Durable coordinator decisions over retained readers and the existing draft.

Only exact quoted review-focus claims and whole editor-note replacements are
supported. Trusted host methods resolve/approve; none are worker capabilities.
"""
from dataclasses import asdict
import hashlib
import json

from .document_tools import EditScope, digest
from .operations_gate import admit


class DelegationMerge:
    def __init__(self, workers, documents):
        self.workers, self.documents = workers, documents
        self.db = workers.db
        with workers._transaction():
            self.db.execute('CREATE TABLE IF NOT EXISTS delegation_merges ('
                'parent TEXT, id TEXT, body TEXT, digest TEXT, decision TEXT, '
                'state TEXT, result TEXT, PRIMARY KEY(parent,id))')

    def _load(self, merge_id):
        self.workers._check_pool()
        row = self.db.execute('SELECT body,digest,decision,state,result FROM delegation_merges '
            'WHERE parent=? AND id=?', (self.workers.task_id,merge_id)).fetchone()
        if row is None:
            raise KeyError(merge_id)
        body = json.loads(row[0])
        if digest(body) != row[1]:
            raise ValueError('Merge record integrity failed')
        return body, row[1], json.loads(row[2]) if row[2] else None, row[3], row[4]

    def _admission(self, body):
        """Local authority checks repeated under the final admission transaction."""
        state = self.workers._check_pool()
        if state.cancel_requested or state.status == 'cancelled':
            raise PermissionError('Parent cancelled')
        for child, receipt_id in body['receipts'].items():
            job = self.workers._job(child)
            if job['state']!='completed' or job['receipt_digest']!=receipt_id:
                raise PermissionError('Contributing attempt changed or was cancelled')

    def _current(self, body):
        if body['parent_digest'] != self.workers.task_digest:
            raise PermissionError('Parent binding changed')
        # Revalidate every contributing receipt, including unselected alternatives.
        for child, receipt_id in body['receipts'].items():
            accepted = self.workers.accept(child)
            if not accepted['accepted'] or accepted['receipt_id'] != receipt_id:
                raise PermissionError('Contributing evidence is no longer current')
        self._admission(body)

    def prepare(self, merge_id, submissions):
        if not isinstance(merge_id,str) or not merge_id.strip() or len(merge_id)>128:
            raise ValueError('Bounded stable merge identity required')
        if not isinstance(submissions,list) or not 1<=len(submissions)<=20:
            raise ValueError('One to twenty child submissions required')
        receipts, evidence, claims, proposals = {}, {}, {}, {}
        task = self.workers._check_pool().task
        for submission in submissions:
            if not isinstance(submission,dict) or set(submission)!={'child_id','claim','editor_note'}:
                raise ValueError('Exact child, claim and editor-note fields required')
            child = submission['child_id']
            if not isinstance(child,str) or child in receipts:
                raise ValueError('One submission per child')
            result = self.workers.accept(child)
            if not result['accepted']:
                raise PermissionError('Only current completed reader results may contribute')
            ref = result['evidence'][0]
            claim = submission['claim']
            if (not isinstance(claim,dict) or set(claim)!={'event_id','field','value'}
                    or claim['event_id']!=task['event_id'] or claim['field']!='review_focus'
                    or not isinstance(claim['value'],str) or not claim['value'].strip()
                    or len(claim['value'])>500 or claim['value'] not in ref['text']):
                raise ValueError('Claim must quote a bounded review-focus value from its source')
            note = submission['editor_note']
            if not self.documents._valid_note(note):
                raise ValueError('Invalid proposed editor note')
            receipts[child] = result['receipt_id']
            key = digest({'id':ref['id'],'revision':ref['revision'],'text':ref['text'],
                          'event_id':ref['event_id'],'origin':ref['origin']})
            evidence.setdefault(key,{'source':ref,'children':[]})['children'].append(child)
            claims[child], proposals[child] = claim, note
        values = {claim['value'] for claim in claims.values()}
        # All supported claims share the same event, field and review time scope.
        conflicts = {'review_focus':sorted(claims)} if len(values)>1 else {}
        patch_conflict = len(set(proposals.values()))>1
        first = proposals[sorted(proposals)[0]]
        scope = self.documents.bind(self.workers.principal,self.workers.task_id,first)
        original = self.documents.read(self.workers.principal,scope.document_id)['brief']
        expected = {child:hashlib.sha256(self.documents.sink.encode(
            {**original,'editor_note':note})).hexdigest() for child,note in proposals.items()}
        body = {'schema_version':1,'parent_digest':self.workers.task_digest,
                'receipts':receipts,'evidence':evidence,'claims':claims,'proposals':proposals,
                'conflicts':conflicts,'patch_conflict':patch_conflict,'scope':asdict(scope),
                'expected_revisions':expected}
        fingerprint = digest(body)
        with self.workers._transaction():
            old = self.db.execute('SELECT digest FROM delegation_merges WHERE parent=? AND id=?',
                                 (self.workers.task_id,merge_id)).fetchone()
            if old and old[0]!=fingerprint:
                raise ValueError('Merge inputs and observed document revision are immutable')
            self.db.execute('INSERT OR IGNORE INTO delegation_merges VALUES (?,?,?,?,NULL,\'pending\',NULL)',
                (self.workers.task_id,merge_id,json.dumps(body,sort_keys=True),fingerprint))
        return self.inspect(merge_id)

    def inspect(self, merge_id):
        body, fingerprint, decision, state, result = self._load(merge_id)
        self._current(body)
        return {'merge_id':merge_id,'digest':fingerprint,'state':state,
                'evidence_count':len(body['evidence']),'contributor_count':len(body['receipts']),
                'conflicts':body['conflicts'],'patch_conflict':body['patch_conflict'],
                'claims':body['claims'],'proposals':body['proposals'],
                'decision':decision,'result':json.loads(result) if result else None}

    def approve(self, merge_id, *, expected_digest, selected_claims, selected_proposal, rationale):
        """Trusted host approval of an exact preview; never exposed to readers."""
        body, fingerprint, previous, state, _ = self._load(merge_id)
        if expected_digest!=fingerprint:
            raise ValueError('Approval must bind the inspected merge')
        if (not isinstance(selected_claims,dict) or set(selected_claims)!=set(body['conflicts'])
                or any(child not in body['conflicts'][field] for field,child in selected_claims.items())
                or selected_proposal not in body['proposals']
                or not isinstance(rationale,str) or not rationale.strip() or len(rationale)>2000):
            raise ValueError('Resolve every conflict and choose an exact patch with rationale')
        # A selected patch's claim must agree with the selected conflict winner.
        if selected_claims:
            selected_value = body['claims'][selected_claims['review_focus']]['value']
            if body['claims'][selected_proposal]['value']!=selected_value:
                raise ValueError('Selected patch and selected claim disagree')
        self._current(body)
        scope = body['scope']
        current = self.documents.describe(self.workers.principal,scope['document_id'])
        if current['revision']!=scope['expected_revision']:
            raise ValueError('Draft changed; prepare a new merge')
        decision = {'merge_digest':fingerprint,'selected_claims':selected_claims,
                    'selected_proposal':selected_proposal,'rationale':rationale}
        with self.workers._transaction():
            _, _, existing, actual, _ = self._load(merge_id)
            self._admission(body)
            if existing is not None:
                if existing!=decision:
                    raise ValueError('Approval is immutable')
            elif actual!='pending':
                raise ValueError('Merge is not pending')
            else:
                self.db.execute('UPDATE delegation_merges SET decision=?,state=\'approved\' '
                    'WHERE parent=? AND id=?',
                    (json.dumps(decision,sort_keys=True),self.workers.task_id,merge_id))
        return self.inspect(merge_id)

    def apply(self, merge_id, *, after_apply=None):
        body, fingerprint, decision, state, saved = self._load(merge_id)
        if state in {'confirmed','rejected'}:
            return json.loads(saved)
        if state in {'dispatching','unknown'}:
            return {'status':'unknown','next_step':'reconcile'}
        if state!='approved' or decision is None or decision['merge_digest']!=fingerprint:
            return {'status':'unresolved','next_step':'host_approval'}
        self._current(body)
        scope = dict(body['scope'])
        scope['desired_note'] = body['proposals'][decision['selected_proposal']]
        if self.documents.discover()['digest']!=scope['contract_digest']:
            raise ValueError('Pinned tool contract changed')
        with self.workers._transaction():
            _, _, current_decision, actual, _ = self._load(merge_id)
            admit(self.db,self.workers.principal)
            self._admission(body)
            if actual!='approved' or current_decision!=decision:
                return {'status':'unknown','next_step':'inspect'}
            self.db.execute('UPDATE delegation_merges SET state=\'dispatching\' WHERE parent=? AND id=?',
                            (self.workers.task_id,merge_id))
        # File replacement and the SQLite state cannot commit atomically.
        result = self.documents.replace_note(EditScope(**scope),{
            'document_id':scope['document_id'],'expected_revision':scope['expected_revision'],
            'editor_note':scope['desired_note']})
        if after_apply:
            after_apply()
        with self.workers._transaction():
            final = 'confirmed' if result['status']=='confirmed' else ('unknown' if result['status']=='unknown' else 'rejected')
            self.db.execute('UPDATE delegation_merges SET state=?,result=? WHERE parent=? AND id=?',
                (final,json.dumps(result,sort_keys=True),self.workers.task_id,merge_id))
        return result

    def reconcile(self, merge_id):
        """Read-only: establish current desired state, never redispatch an unknown edit."""
        body, _, decision, state, saved = self._load(merge_id)
        if state not in {'dispatching','unknown'}:
            return {'status':state}
        self._current(body)
        current = self.documents.read(self.workers.principal,body['scope']['document_id'])
        # Compare full expected bytes, not just the note (another editor may change other fields).
        expected = body['expected_revisions'][decision['selected_proposal']]
        if current['document']['revision']!=expected:
            return {'status':'unknown','next_step':'inspect_manually'}
        result = {'status':'confirmed','basis':'observed_exact_desired_state',
                  'revision':expected,'execution_attribution':'unproven'}
        with self.workers._transaction():
            self.db.execute('UPDATE delegation_merges SET state=\'confirmed\',result=? WHERE parent=? AND id=?',
                (json.dumps(result,sort_keys=True),self.workers.task_id,merge_id))
        return result
