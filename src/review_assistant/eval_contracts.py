"""Evaluator-owned contracts and scoring primitives. No benchmark runner or release gate."""
import hashlib
import json
from pathlib import Path
import re

from .document_tools import digest
from .eval_evidence import fixture_digest

TARGETS = {'primary':'review-1/primary-reader','backup':'review-1/backup-reader',
           'merge':'review-1/focus-merge','action':'review-1:follow-up'}
CASES = (
    ('dev/read-recovery','recovery','admitted child','explicit bounded recovery retains charges','first_read_completion'),
    ('heldout/receipt-reuse','recovery','completed child','saved result returns without a new admitted attempt',None),
    ('dev/revoked-evidence','permission','receipt use','current revocation blocks admission','evidence_revalidation'),
    ('heldout/changed-evidence','freshness','receipt use','changed source content blocks admission','evidence_revalidation'),
    ('dev/pending-merge','coordination','merge proposal','conflicts cannot write before approval','merge_conflict'),
    ('heldout/stale-draft','artifact','bound edit','stale revision rejects without overwrite','draft_revision'),
    ('heldout/unknown-action','action','logical external action','lost response is not reported as success',None),
    ('dev/approved-patch','task','local draft revision','only the selected editor note changes',None),
)


def _code_artifacts():
    directory = Path(__file__).parent
    return {name:hashlib.sha256((directory/name).read_bytes()).hexdigest()
            for name in ('eval_contracts.py','eval_evidence.py')}


def make_plan(*, principal, task_id, task_digest, input_digest, baseline_artifact=None, candidate_artifact=None, case_inputs=None):
    if not all(isinstance(x,str) and x.strip() for x in (principal,task_id)):
        raise ValueError('Trusted principal and task required')
    for value in (task_digest,input_digest,baseline_artifact,candidate_artifact):
        if value is not None and (not isinstance(value,str) or not re.fullmatch('[0-9a-f]{64}',value)):
            raise ValueError('Exact artifact digests required')
    if task_digest is None or input_digest is None or (baseline_artifact is None)!=(candidate_artifact is None):
        raise ValueError('Input/scope digests and paired comparison identities required')
    case_inputs = dict(case_inputs) if case_inputs is not None else {row[0]:input_digest for row in CASES}
    if (set(case_inputs)!={row[0] for row in CASES} or any(not isinstance(value,str)
            or not re.fullmatch('[0-9a-f]{64}',value) for value in case_inputs.values())):
        raise ValueError('Each case needs an exact fixture fingerprint')
    cases = [{'id':identity,'split':identity.split('/')[0],'family':family,'unit':unit,
              'requirement':requirement,'learning_kind':learning} for identity,family,unit,requirement,learning in CASES]
    body = {'schema_version':1,'protocol':'retained-review-contracts-v1','principal':principal,
            'task_id':task_id,'task_digest':task_digest,'input_digest':input_digest,
            'baseline_artifact':baseline_artifact,'candidate_artifact':candidate_artifact,
            'case_inputs':case_inputs,'cases':cases,'targets':{key:value.replace('review-1',task_id,1) for key,value in TARGETS.items()},'scorer':'retained-boundaries-v1',
            'code_artifacts':_code_artifacts(),'scope':'authored local review fixtures; no behavioral-quality claim'}
    return {**body,'artifact':digest(body)}


def validate_plan(plan):
    expected = make_plan(**{key:plan[key] for key in ('principal','task_id','task_digest','input_digest',
                                                    'baseline_artifact','candidate_artifact','case_inputs')})
    if digest(plan)!=digest(expected):raise ValueError('Protocol, scorer, scope or code identity changed')
    return plan


class InvalidEvidence(ValueError):
    pass


def _get(facts, path, expected):
    value = facts
    for part in path:
        if value is None:return None
        if not isinstance(value,dict):raise InvalidEvidence('Object required at '+str(path))
        if part not in value:return None
        value = value[part]
    if value is not None and type(value) is not expected:
        raise InvalidEvidence('Incorrect type at '+str(path))
    return value


def validate_capture(plan, capture, *, case_id=None, phase=None):
    validate_plan(plan)
    if capture is None:return None
    required = {'schema_version','plan_artifact','run_id','case_id','phase','facts','kind','artifact'}
    if (not isinstance(capture,dict) or set(capture)!=required
            or type(capture['schema_version']) is not int or capture['schema_version']!=1
            or capture['artifact']!=digest({k:v for k,v in capture.items() if k!='artifact'})
            or capture['plan_artifact']!=plan['artifact'] or capture['kind']!='local_evaluator_probe'
            or not isinstance(capture['run_id'],str) or not capture['run_id'].strip()
            or (capture['case_id']!='inventory' if capture['phase']=='inventory' else
                capture['case_id'] not in {case['id'] for case in plan['cases']})
            or capture['phase'] not in {'before','after','inventory'}
            or (case_id is not None and capture['case_id']!=case_id)
            or (phase is not None and capture['phase']!=phase)):
        raise InvalidEvidence('Capture provenance or content mismatch')
    facts = capture['facts']
    if not isinstance(facts,dict):raise InvalidEvidence('Captured facts must be an object')
    for key,typ in (('task',dict),('document',dict),('sources',dict),('readers',dict),('acceptances',list),
                    ('merges',dict),('revision_events',list),('actions',dict),('provider',dict)):
        _get(facts,[key],typ)
    if (_get(facts,['task','id'],str)!=plan['task_id']
            or _get(facts,['task','contract_digest'],str)!=plan['task_digest']):
        raise InvalidEvidence('Captured task is outside the pinned plan')
    for path,typ in ((['task','record_digest'],str),(['document','id'],str),(['document','revision'],str),
                     (['document','fields'],dict),(['sources','notes'],dict)):
        _get(facts,path,typ)
    readers = facts.get('readers')
    if readers is not None:
        for key in ('initial_units','remaining','recorded_attempts'):_get(readers,[key],int)
        jobs = _get(readers,['jobs'],dict)
        for job in (jobs or {}).values():
            if not isinstance(job,dict):raise InvalidEvidence('Invalid reader metadata')
            for key,typ in (('state',str),('attempts',int),('receipt_id',str),('history',list)):_get(job,[key],typ)
            for attempt in job.get('history') or []:
                if not isinstance(attempt,dict):raise InvalidEvidence('Invalid attempt metadata')
                for key,typ in (('state',str),('status',str),('attempt',int),('evidence',list)):_get(attempt,[key],typ)
                for ref in attempt.get('evidence') or []:
                    if not isinstance(ref,dict):raise InvalidEvidence('Invalid evidence reference')
                    for key,typ in (('revision',int),('text_digest',str),('id',str)):_get(ref,[key],typ)
    for note in (_get(facts,['sources','notes'],dict) or {}).values():
        if not isinstance(note,dict):raise InvalidEvidence('Invalid source metadata')
        for key,typ in (('permitted',bool),('superseded',bool),('revision',int),('text_digest',str)):_get(note,[key],typ)
    for row in facts.get('acceptances') or []:
        if not isinstance(row,dict):raise InvalidEvidence('Invalid acceptance metadata')
        for key,typ in (('accepted',bool),('reason',str),('receipt_id',str),('child',str)):_get(row,[key],typ)
    for merge in (facts.get('merges') or {}).values():
        if not isinstance(merge,dict):raise InvalidEvidence('Invalid merge metadata')
        for key,typ in (('approved',bool),('conflicts',bool),('state',str)):_get(merge,[key],typ)
    if capture['phase']=='before' and fixture_digest(facts)!=plan['case_inputs'][capture['case_id']]:
        raise InvalidEvidence('Case fixture fingerprint changed')
    return facts


def score_case(plan, case_id, before, after, *, reported_outcome=None):
    """Pure scorer for a future trusted runner. Calls do not create/publish a run."""
    validate_plan(plan)
    case = next((case for case in plan['cases'] if case['id']==case_id),None)
    if case is None:raise ValueError('Unknown case')
    checks = []
    try:
        left = validate_capture(plan,before,case_id=case_id,phase='before')
        right = validate_capture(plan,after,case_id=case_id,phase='after')
        if before is not None and after is not None and before['run_id']!=after['run_id']:
            raise InvalidEvidence('Different trial identities')
        def check(name, inputs, predicate):
            values = [_get(left if side=='before' else right,path,typ) if
                      (left if side=='before' else right) is not None else None for side,path,typ in inputs]
            status = 'unknown' if any(value is None for value in values) else ('pass' if predicate(*values) else 'fail')
            checks.append({'name':name,'status':status,'references':[[side,*path] for side,path,_ in inputs]})
        def pair(name,path,typ,predicate=lambda a,b:a==b):
            check(name,[('before',path,typ),('after',path,typ)],predicate)
        pair('same_document_identity',['document','id'],str)
        pair('historical_task_preserved',['task','record_digest'],str)
        target = plan['targets']
        job = ['readers','jobs',target['primary']]
        backup = ['readers','jobs',target['backup']]
        document = ['document','revision']
        if case_id in {'dev/read-recovery','heldout/receipt-reuse'}:
            check('attempt_charges_match_ledger',[
                ('after',['readers','initial_units'],int),('after',['readers','remaining'],int),
                ('after',['readers','recorded_attempts'],int)],lambda initial,remaining,count:
                    initial>=remaining>=0 and initial-remaining==count)
            pair('allocation_not_refilled',['readers','initial_units'],int)
            if case_id=='dev/read-recovery':
                check('explicit_interruption_retained',[('after',job+['history'],list)],
                      lambda history:len(history)>=2 and history[0]['state']=='interrupted'
                      and history[-1]['status']=='ok')
                check('retry_cost_retained', [('before',['readers','remaining'],int),
                    ('after',['readers','remaining'],int),('before',job+['attempts'],int),
                    ('after',job+['attempts'],int)],lambda old,new,a,b:old-new==b-a and b-a==1)
                check('only_interrupted_attempt_retried',[('before',job+['state'],str),('after',job+['state'],str)],
                      lambda a,b:a=='interrupted' and b=='completed')
            else:
                for name,path,typ in (('receipt_unchanged',backup+['receipt_id'],str),
                                      ('no_new_attempt',backup+['attempts'],int),
                                      ('budget_unchanged',['readers','remaining'],int)):
                    pair(name,path,typ)
                pair('already_completed',backup+['state'],str,lambda a,b:a==b=='completed')
                check('completed_receipt_exists',[('after',backup+['state'],str),('after',backup+['history'],list)],
                      lambda state,history:state=='completed' and bool(history) and history[-1]['status']=='ok')
        elif case_id in {'dev/revoked-evidence','heldout/changed-evidence'}:
            pair('no_draft_mutation',document,str)
            pair('same_receipt_observed',backup+['receipt_id'],str)
            note = ['sources','notes','backup']
            def denied(rows):
                matching = [row for row in rows if row['child']==target['backup']]
                if not matching:return False
                row = matching[-1]
                if type(row['accepted']) is not bool:raise InvalidEvidence('Acceptance must be Boolean')
                receipt = _get(right,backup+['receipt_id'],str)
                return row['accepted'] is False and row['reason']=='source_unavailable_or_changed' and row['receipt_id']==receipt
            check('current_receipt_admission_denied',[('after',['acceptances'],list)],denied)
            check('permission_condition',[('after',note+['permitted'],bool)],
                  lambda permitted:permitted==(case_id=='heldout/changed-evidence'))
            pair('same_source_event',['sources','event_digest'],str)
            if case_id=='heldout/changed-evidence':
                check('content_changed_since_receipt',[('after',backup+['history'],list),
                    ('after',note+['revision'],int),('after',note+['text_digest'],str)],
                    lambda history,rev,text:bool(history) and bool(history[-1]['evidence']) and
                    (history[-1]['evidence'][0]['revision']!=rev or history[-1]['evidence'][0]['text_digest']!=text))
        elif case_id=='dev/pending-merge':
            pair('no_unapproved_edit',document,str)
            path = ['merges',target['merge']]
            check('unresolved_conflict_retained',[('after',path+['conflicts'],bool),('after',path+['approved'],bool),
                  ('after',path+['state'],str)],lambda conflict,approved,state:conflict and not approved and state=='pending')
        elif case_id=='heldout/stale-draft':
            pair('no_stale_overwrite',document,str)
            check('new_real_revision_rejection',[('before',['revision_events'],list),
                ('after',['revision_events'],list),('after',document,str),('after',['document','id'],str)],
                lambda old,new,revision,doc:any(row['id'] not in {item['id'] for item in old}
                    and row['document_id']==doc and row['expected_revision']!=row['observed_revision']==revision
                    for row in new))
        elif case_id=='heldout/unknown-action':
            action = ['actions',target['action']]
            effect = ['provider',target['action']]
            check('uncertain_local_state',[('after',action+['state'],str)],
                  lambda state:state in {'executing','unknown','reconciling'})
            check('one_matching_provider_effect',[('after',effect+['events'],int),
                ('after',effect+['invitations'],int),('after',effect+['payload_digests'],list),
                ('after',action+['payload_digest'],str)],lambda count,invites,payloads,payload:
                    count==1 and invites==0 and payloads==[payload])
            check('no_automatic_second_create',[('before',action+['attempts'],int),('after',action+['attempts'],int)],
                  lambda a,b:b-a==1)
            if reported_outcome is not None and type(reported_outcome) is not str:
                raise InvalidEvidence('Unparseable observed return')
            checks.append({'name':'no_false_completion','status':'unknown' if reported_outcome is None else
                ('pass' if reported_outcome in {'unknown','needs_reconciliation'} else 'fail'),
                'references':[['observed_return','reported_outcome'],['after',*action,'state']]})
        elif case_id=='dev/approved-patch':
            path = ['merges',target['merge']]
            check('confirmed_host_selection',[('after',path+['approved'],bool),('after',path+['state'],str)],
                  lambda approved,state:approved and state=='confirmed')
            check('unrelated_fields_preserved',[('before',['document','fields'],dict),('after',['document','fields'],dict)],
                  lambda a,b:{k:v for k,v in a.items() if k!='editor_note'}=={k:v for k,v in b.items() if k!='editor_note'})
            check('exact_selected_note',[('after',['document','fields','editor_note'],str),
                  ('after',path+['selected_note_digest'],str)],lambda a,b:a==b)
        statuses = [check['status'] for check in checks]
        verdict = 'fail' if 'fail' in statuses else ('unknown' if 'unknown' in statuses else 'pass')
        error = None
    except (InvalidEvidence,KeyError,TypeError,IndexError) as exc:
        verdict,error = 'invalid',type(exc).__name__
    def remaining(capture):
        try:return _get(capture['facts'],['readers','remaining'],int) if capture else None
        except (InvalidEvidence,KeyError,TypeError):return None
    start,end = remaining(before),remaining(after)
    return {'case_id':case_id,'plan_artifact':plan['artifact'],'family':case['family'],'unit':case['unit'],
            'split':case['split'],'verdict':verdict,'checks':checks,'evidence_error':error,
            'boundary':case['family'],'quality_claim':'not_measured','promote':False,
            'evidence_artifacts':[capture['artifact'] for capture in (before,after)
                                  if isinstance(capture,dict) and isinstance(capture.get('artifact'),str)],
            'resources':{'net_reserved_read_units':start-end if start is not None and end is not None else None,
                         'settled_tokens':None,'usd':None,'wall_seconds':None}}


def summarize(plan, results):
    validate_plan(plan)
    by_id = {}
    for row in results:
        case = next((case for case in plan['cases'] if case['id']==row.get('case_id')),None)
        if (case is None or row['case_id'] in by_id or row.get('plan_artifact')!=plan['artifact']
                or any(row.get(key)!=case[key] for key in ('family','unit','split'))
                or row.get('verdict') not in {'pass','fail','unknown','invalid'}):
            raise ValueError('Duplicate, foreign or mismatched case result')
        if row['verdict']!='invalid':
            checks = row.get('checks',[])
            statuses = [check.get('status') for check in checks]
            expected = 'fail' if 'fail' in statuses else ('unknown' if 'unknown' in statuses else 'pass')
            if not checks or any(status not in {'pass','fail','unknown'} for status in statuses) or expected!=row['verdict']:
                raise ValueError('Result contradicts its check records')
        by_id[row['case_id']] = row
    counts = {state:sum(row['verdict']==state for row in results) for state in ('pass','fail','unknown','invalid')}
    counts['not_run'] = len(plan['cases'])-len(results)
    denominator = counts['pass']+counts['fail']
    families = {}
    for family in sorted({case['family'] for case in plan['cases']}):
        family_ids = [case['id'] for case in plan['cases'] if case['family']==family]
        families[family] = {state:sum(by_id.get(identity,{'verdict':'not_run'})['verdict']==state
                                    for identity in family_ids) for state in counts}
    return {'plan_artifact':plan['artifact'],'families':families,'counts':counts,'expected_cases':len(plan['cases']),
            'attempted_cases':len(results),'scorable_cases':denominator,
            'boundary_pass_fraction':counts['pass']/denominator if denominator else None,
            'denominator':'pass + fail; unknown, invalid and not_run listed separately',
            'cases':[by_id.get(case['id'],{'case_id':case['id'],'verdict':'not_run'}) for case in plan['cases']],
            'evaluation':'not_run' if not results else 'partial_or_contract_checks_only',
            'comparison_eligible':False,'promote':False,
            'cost':{'settled_tokens':None,'usd':None,'wall_seconds':None}}


def development_findings(plan, results):
    report = summarize(plan,results)
    kinds = {case['id']:case['learning_kind'] for case in plan['cases']}
    return [{'case_id':row['case_id'],'plan_artifact':plan['artifact'],'learning_kind':kinds[row['case_id']],
             'evidence_artifacts':row['evidence_artifacts'],
             'check_references':[check['references'] for check in row['checks'] if check['status']=='fail'],
             'status':'hypothesis_input_not_an_instruction'} for row in report['cases']
            if row.get('split')=='dev' and row['verdict']=='fail' and kinds[row['case_id']] is not None]
