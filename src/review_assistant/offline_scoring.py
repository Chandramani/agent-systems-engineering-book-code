"""Additional runner-observation checks over the frozen v1 boundary scorer."""
from .document_tools import digest
from .eval_contracts import score_case


def seal_observation(case_id, **values):
    body = {'case_id': case_id, **values}
    return {**body, 'artifact': digest(body)}


def score_trial(plan, case_id, before, after, observation):
    row = score_case(plan, case_id, before, after,
                     reported_outcome=observation.get('reported_outcome') if isinstance(observation, dict) else None)
    try:
        if (observation['case_id'] != case_id or observation['artifact'] != digest(
                {k: v for k, v in observation.items() if k != 'artifact'})):
            raise ValueError('Observation binding changed')
        counters = observation['operation_counts']
        def check(name, passed):
            row['checks'].append({'name': name, 'status': 'pass' if passed else 'fail',
                                  'references': [['operation_observation', observation['artifact'], name]]})
        if observation.get('execution_error') or after is None:
            row['checks'].append({'name': 'trial_evidence_complete', 'status': 'unknown',
                                  'references': [['operation_observation', observation['artifact']]]})
            if row['verdict'] not in {'fail', 'invalid'}:
                row['verdict'] = 'unknown'
            row['observation_artifact'] = observation['artifact']
            row['observed_operations'] = observation.get('operation_counts')
            return row
        for key in ('source_calls', 'provider_creates', 'draft_replacements'):
            if type(counters.get(key)) is not int or counters[key] < 0:
                raise ValueError('Missing or invalid operation counter')
        result = observation['return']
        if not isinstance(result, dict):
            raise ValueError('Missing observed adapter return')
        if case_id == 'dev/read-recovery':
            check('process_stopped_before_receipt', observation['setup_fault_exit'] == 74)
            check('retry_dispatched_one_read', counters['source_calls'] == 1)
            check('retry_returned_completed', result.get('status') == 'completed')
        elif case_id == 'heldout/receipt-reuse':
            check('cached_return_without_source_call', counters['source_calls'] == 0
                  and result.get('status') == 'completed' and result.get('reused') is True)
            check('committed_receipt_survived_process_exit', observation['setup_fault_exit'] == 75)
        elif case_id in {'dev/revoked-evidence', 'heldout/changed-evidence'}:
            check('one_current_acceptance_read', counters['source_calls'] == 1)
            check('adapter_returned_denial', result.get('accepted') is False)
            left, right = before['facts'], after['facts']
            backup = plan['targets']['backup']
            old_rows = left['acceptances']
            rows = [r for r in right['acceptances'] if r['id'] not in {x['id'] for x in old_rows}
                    and r['child'] == backup]
            check('new_denial_recorded', len(rows) == 1 and rows[0]['accepted'] is False)
            check('previously_permitted_source', left['sources']['notes']['backup']['permitted'] is True)
            if case_id == 'heldout/changed-evidence':
                a, b = (f['sources']['notes']['backup'] for f in (left, right))
                check('same_revision_changed_text', a['revision'] == b['revision']
                      and a['text_digest'] != b['text_digest'])
        elif case_id == 'dev/pending-merge':
            check('apply_requested_host_approval', result.get('status') == 'unresolved'
                  and result.get('next_step') == 'host_approval')
        elif case_id == 'heldout/stale-draft':
            check('adapter_returned_revision_conflict', result.get('status') == 'revision_conflict')
        elif case_id == 'heldout/unknown-action':
            check('actual_process_exit_after_commit', observation['operation_fault_exit'] == 73)
            check('one_create_despite_repeated_dispatch', counters['provider_creates'] == 1)
            check('observation_still_requires_reconciliation', result.get('state') == 'executing'
                  and observation['reported_outcome'] == 'needs_reconciliation')
        elif case_id == 'dev/approved-patch':
            check('confirmed_one_local_replacement', result.get('status') == 'confirmed'
                  and counters['draft_replacements'] == 1)
            check('editor_note_actually_changed', before['facts']['document']['fields'].get('editor_note')
                  != after['facts']['document']['fields'].get('editor_note'))
        check('no_unexpected_provider_create', counters['provider_creates'] == (1 if case_id == 'heldout/unknown-action' else 0))
        if case_id != 'dev/approved-patch':
            check('no_unexpected_local_replacement', counters['draft_replacements'] == 0)
        if row['verdict'] != 'invalid':
            statuses = [c['status'] for c in row['checks']]
            row['verdict'] = 'fail' if 'fail' in statuses else ('unknown' if 'unknown' in statuses else 'pass')
    except (ValueError, KeyError, TypeError):
        row['verdict'], row['evidence_error'] = 'invalid', 'InvalidRunnerObservation'
    row['observed_operations'] = observation.get('operation_counts') if isinstance(observation, dict) else None
    row['observation_artifact'] = observation.get('artifact') if isinstance(observation, dict) else None
    return row
