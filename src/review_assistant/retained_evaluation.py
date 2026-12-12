"""Prepare and inventory evaluation evidence without executing or scoring cases."""
from contextlib import contextmanager
import json
from pathlib import Path

from .document_tools import digest
from .eval_contracts import make_plan, summarize, validate_capture, validate_plan
from .eval_evidence import fixture_digest, probe, seal_capture
from .workspace import open_project

STAGES = ('eval-plan','eval-capture','eval-validate','eval-status')
PLAN_ID = 'review-1/evaluation-plan-v1'
BUNDLE_ID = 'review-1/evaluation-inventory-v1'


class EvaluationPreparation:
    def __init__(self,project,*,principal):
        self.project,self.db,self.principal = project,project.store.connection,principal
        task = project.store.load(project.current['source_task_id'])
        if task.task['principal']!=principal:raise PermissionError('Foreign evaluation scope')
        with self._transaction():
            self.db.execute('CREATE TABLE IF NOT EXISTS review_eval_plans ('
                'principal TEXT, id TEXT, body TEXT, PRIMARY KEY(principal,id))')
            self.db.execute('CREATE TABLE IF NOT EXISTS review_eval_bundles ('
                'principal TEXT, id TEXT, plan_id TEXT, body TEXT, PRIMARY KEY(principal,id))')

    @contextmanager
    def _transaction(self):
        if self.db.in_transaction:raise ValueError('Evaluation preparation requires its own transaction')
        self.db.execute('BEGIN IMMEDIATE')
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    @staticmethod
    def _id(identity):
        if not isinstance(identity,str) or not identity.strip() or len(identity)>128:
            raise ValueError('Bounded stable identity required')

    def _save(self,table,identity,body,plan_id=None):
        self._id(identity)
        encoded = json.dumps(body,sort_keys=True)
        with self._transaction():
            old = self.db.execute(f'SELECT body FROM {table} WHERE principal=? AND id=?',
                                  (self.principal,identity)).fetchone()
            if old and old[0]!=encoded:raise ValueError('Prepared evidence identity is immutable')
            if table=='review_eval_plans':
                self.db.execute('INSERT OR IGNORE INTO review_eval_plans VALUES (?,?,?)',
                                (self.principal,identity,encoded))
            else:
                bound = self.db.execute('SELECT plan_id FROM review_eval_bundles WHERE principal=? AND id=?',
                                       (self.principal,identity)).fetchone()
                if bound and bound[0]!=plan_id:raise ValueError('Bundle plan binding changed')
                self.db.execute('INSERT OR IGNORE INTO review_eval_bundles VALUES (?,?,?,?)',
                                (self.principal,identity,plan_id,encoded))
        return body

    def prepare(self,plan_id,sources):
        facts = probe(self.project,sources,principal=self.principal)
        plan = make_plan(principal=self.principal,task_id=facts['task']['id'],
                         task_digest=facts['task']['contract_digest'],input_digest=fixture_digest(facts))
        self._save('review_eval_plans',plan_id,plan)
        return self.plan(plan_id)

    def plan(self,plan_id):
        row = self.db.execute('SELECT body FROM review_eval_plans WHERE principal=? AND id=?',
                              (self.principal,plan_id)).fetchone()
        if row is None:raise KeyError(plan_id)
        plan = validate_plan(json.loads(row[0]))
        task = self.project.store.load(self.project.current['source_task_id']).task
        if (plan['principal']!=self.principal or plan['task_id']!=task['task_id']
                or plan['task_digest']!=digest(task)):
            raise PermissionError('Pinned evaluation task changed')
        return plan

    def capture(self,plan_id,bundle_id,sources,*,action_path=None,provider_path=None):
        plan = self.plan(plan_id)
        facts = probe(self.project,sources,principal=self.principal,
                      action_path=action_path,provider_path=provider_path)
        if fixture_digest(facts)!=plan['input_digest']:
            raise ValueError('Prepared fixture changed; prepare a new plan')
        # Inventory is not a before/after trial and cannot be submitted to score_case.
        body = seal_capture(plan,run_id=bundle_id,case_id='inventory',phase='inventory',facts=facts)
        validate_capture(plan,body,phase='inventory')
        self._save('review_eval_bundles',bundle_id,body,plan_id)
        return {'bundle_artifact':body['artifact'],'validation':'valid','evaluation':'not_run'}

    def validate(self,plan_id,bundle_id):
        plan = self.plan(plan_id)
        row = self.db.execute('SELECT plan_id,body FROM review_eval_bundles WHERE principal=? AND id=?',
                              (self.principal,bundle_id)).fetchone()
        if row is None:raise KeyError(bundle_id)
        if row[0]!=plan_id:raise ValueError('Bundle belongs to another plan')
        body = json.loads(row[1])
        validate_capture(plan,body,phase='inventory')
        return {'bundle_artifact':body['artifact'],'validation':'valid','evaluation':'not_run',
                'limitations':['inventory_not_a_trial','no_atomic_snapshot_across_provider_and_draft',
                               'historical_execution_version_unrecorded']}

    def status(self,plan_id):
        plan = self.plan(plan_id)
        return {'status':'prepared','protocol':plan['protocol'],'plan_artifact':plan['artifact'],
                **summarize(plan,[])}


def continue_evaluation(directory,stage):
    from .tutorial import load_sources
    sources = load_sources(directory)
    with open_project(directory) as project:
        historical = project.store.load('review-1').record()
        preparation = EvaluationPreparation(project,principal='reader')
        if stage=='eval-plan':
            plan = preparation.prepare(PLAN_ID,sources)
            result = {'status':'prepared','case_count':len(plan['cases']),'evaluation':'not_run'}
        elif stage=='eval-capture':
            result = {'status':'captured',**preparation.capture(PLAN_ID,BUNDLE_ID,sources,
                action_path=Path(directory)/'actions.sqlite',provider_path=Path(directory)/'provider.sqlite')}
        elif stage=='eval-validate':
            result = {'status':'validated',**preparation.validate(PLAN_ID,BUNDLE_ID)}
        elif stage=='eval-status':
            result = preparation.status(PLAN_ID)
        else:raise ValueError('Unknown evaluation preparation stage')
        return {'stage':stage,'task_id':'review-1','result':result,
                'historical_task_unchanged':project.store.load('review-1').record()==historical,
                'document':project.documents.describe('reader',project.current['document_id'])}
