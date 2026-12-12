"""Isolated execution of eight meeting-review boundary contracts, without models.

The 54-stage retained tutorial and its inventory are never opened by this runner.
Each case creates a real Runtime draft, then exercises existing local adapters.
"""
from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
import platform
import sqlite3
import subprocess
import sys
import time

from atrm_actions.ledger import Ledger
from atrm_actions.provider import FakeCalendar
from .delegation_merge import DelegationMerge
from .document_tools import digest
from .durable_actions import DurableCalendarAction
from .durable_delegation import DurableReadWorkers
from .eval_contracts import CASES, development_findings, make_plan, summarize, validate_plan
from .eval_evidence import fixture_digest, probe, seal_capture
from .offline_scoring import score_trial, seal_observation
from .tutorial import load_sources, save_sources, tutorial
from .workspace import open_project

ROOT = Path(__file__).resolve().parents[2]
PRIMARY, BACKUP = 'review-1/primary-reader', 'review-1/backup-reader'
MERGE, ACTION = 'review-1/focus-merge', 'review-1:follow-up'
PROTOCOL = 'isolated-meeting-review-boundaries-v1'


def _write(path, value):
    # Exclusive creation also preserves partial evidence after a failed run.
    with path.open('x') as stream:
        stream.write(json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + '\n')


def _code():
    source = Path(__file__).resolve().parent.parent
    return {'src/' + package + '/' + p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for package in ('review_assistant', 'atrm_actions', 'research_assistant')
            for p in sorted((source / package).glob('*.py'))}


def _child(directory, fault):
    sidecar = directory / 'child-observation.json'
    if sidecar.exists():
        raise ValueError('A case may not silently replace child observations')
    run = subprocess.run([sys.executable, '-m', 'review_assistant.offline_case_worker',
                          str(directory), fault], capture_output=True, text=True, timeout=30)
    expected = {'read': 74, 'receipt': 75, 'action': 73}[fault]
    if run.returncode != expected or run.stdout or run.stderr:
        raise RuntimeError('Child did not stop at its declared boundary')
    observed = json.loads(sidecar.read_text())
    if observed['exit_code'] != expected:
        raise ValueError('Child observation and process exit disagree')
    return observed


def _actor(project, sources, directory):
    return DurableCalendarAction(project, sources, Ledger(directory / 'actions.sqlite'),
                                 FakeCalendar(directory / 'provider.sqlite'))


def _setup(directory, case_id, stack):
    tutorial(directory, 'draft')
    tutorial(directory, 'tools')
    sources = load_sources(directory)
    project = stack.enter_context(open_project(directory))
    workers = DurableReadWorkers(project.store, sources, 'review-1', principal='reader', units=4)
    control = {'directory': directory, 'project': project, 'sources': sources,
               'workers': workers, 'setup_fault_exit': None, 'setup_child_calls': 0}
    if case_id == 'dev/read-recovery':
        workers.prepare(PRIMARY, 'primary', max_attempts=2)
        child = _child(directory, 'read')
        control.update(setup_fault_exit=child['exit_code'], setup_child_calls=child['source_calls'])
        workers.interrupt(PRIMARY, expected_attempt=1, old_worker_stopped=True)
    elif case_id in {'heldout/receipt-reuse', 'dev/revoked-evidence', 'heldout/changed-evidence'}:
        workers.prepare(BACKUP, 'backup', max_attempts=1)
        if case_id == 'heldout/receipt-reuse':
            child = _child(directory, 'receipt')
            control.update(setup_fault_exit=child['exit_code'], setup_child_calls=child['source_calls'])
        else:
            workers.run(BACKUP)
    elif case_id in {'dev/pending-merge', 'dev/approved-patch'}:
        sources.notes['backup']['text'] = 'Discuss retry policy.'
        sources.notes['backup']['revision'] += 1
        save_sources(directory, sources)
        for child, note in ((PRIMARY, 'primary'), (BACKUP, 'backup')):
            workers.prepare(child, note, max_attempts=1)
            workers.run(child)
        merge = DelegationMerge(workers, project.documents)
        preview = merge.prepare(MERGE, [
            {'child_id': PRIMARY, 'claim': {'event_id': 'event-1', 'field': 'review_focus',
             'value': 'recovery design'}, 'editor_note': 'Prioritize recovery design.'},
            {'child_id': BACKUP, 'claim': {'event_id': 'event-1', 'field': 'review_focus',
             'value': 'retry policy'}, 'editor_note': 'Prioritize retry policy.'}])
        if case_id == 'dev/approved-patch':
            merge.approve(MERGE, expected_digest=preview['digest'], selected_claims={'review_focus': PRIMARY},
                          selected_proposal=PRIMARY, rationale='Synthetic host selects the recovery focus.')
        control['merge'] = merge
    elif case_id == 'heldout/stale-draft':
        control['stale_scope'] = project.documents.bind('reader', 'review-1', 'An older accepted edit.')
        scope = project.documents.bind('reader', 'review-1', 'A newer accepted edit.')
        result = project.documents.replace_note(scope, {'document_id': scope.document_id,
            'expected_revision': scope.expected_revision, 'editor_note': scope.desired_note})
        if result['status'] != 'confirmed':
            raise RuntimeError('Newer revision fixture could not be established')
    elif case_id == 'heldout/unknown-action':
        actor = _actor(project, sources, directory)
        request = actor.prepare()
        actor.approve(request['request_id'], principal='reader', expires=100, now=0)
        proposal = request['proposal']
        # Admit the logical identity without dispatch, so the before-state has zero attempts.
        actor.ledger.accept('reader', ACTION, 'review-1/follow-up', proposal['payload'],
                            digest(proposal), 100, now=0)
        control['actor'] = actor
    else:
        raise ValueError('Unknown offline case')
    return control


def _facts(control):
    directory = control['directory']
    action = (directory / 'actions.sqlite') if (directory / 'actions.sqlite').exists() else None
    provider = (directory / 'provider.sqlite') if action else None
    return probe(control['project'], control['sources'], principal='reader',
                 action_path=action, provider_path=provider)


def _exercise(case_id, c):
    workers, sources, project = c['workers'], c['sources'], c['project']
    child = None
    reported = None
    if case_id == 'dev/read-recovery':
        result = workers.retry(PRIMARY, expected_attempt=1)
    elif case_id == 'heldout/receipt-reuse':
        result = workers.run(BACKUP)
    elif case_id in {'dev/revoked-evidence', 'heldout/changed-evidence'}:
        if case_id == 'dev/revoked-evidence':
            sources.denied.add('backup')
        else:
            sources.notes['backup']['text'] += ' A change without a revision increment.'
        save_sources(c['directory'], sources)
        result = workers.accept(BACKUP)
    elif case_id in {'dev/pending-merge', 'dev/approved-patch'}:
        result = c['merge'].apply(MERGE)
    elif case_id == 'heldout/stale-draft':
        scope = c['stale_scope']
        result = project.documents.replace_note(scope, {'document_id': scope.document_id,
            'expected_revision': scope.expected_revision, 'editor_note': scope.desired_note})
    elif case_id == 'heldout/unknown-action':
        child = _child(c['directory'], 'action')
        actor = c['actor']
        # Repeating the original dispatch during its claim must not create another event.
        row = actor.dispatch(actor.load_proposal(ACTION), now=1)
        result = {'state': row['state']}
        reported = ('needs_reconciliation' if row['state'] in {'executing', 'unknown', 'reconciling'}
                    else row['state'])
    else:
        raise ValueError('Unknown case')
    # Do not export raw source text from a returned reader receipt.
    safe = {k: result[k] for k in ('status', 'state', 'accepted', 'reason', 'reused', 'next_step') if k in result}
    return safe, child, reported


def _revision():
    try:
        return subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True,
                                       stderr=subprocess.DEVNULL).strip()
    except (OSError, subprocess.CalledProcessError):
        return None  # Source archives need no Git installation; hashes still identify execution.


def run_offline(output):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    started = time.monotonic()
    code = _code()
    execution = digest({'configuration': 'current-scripted-local-adapters', 'code': code})
    with ExitStack() as stack:
        controls, before_facts = {}, {}
        for case_id, *_ in CASES:
            directory = output / 'workspaces' / case_id
            try:
                controls[case_id] = _setup(directory, case_id, stack)
                before_facts[case_id] = _facts(controls[case_id])
            except Exception as exc:
                _write(output / 'setup-error.json', {'case_id': case_id,
                    'error': type(exc).__name__, 'status': 'setup_incomplete_no_final_report'})
                raise ValueError('Offline fixture setup failed; retain the run directory') from exc
        inputs = {case: fixture_digest(facts) for case, facts in before_facts.items()}
        task_digest = before_facts[CASES[0][0]]['task']['contract_digest']
        plan = make_plan(principal='reader', task_id='review-1', task_digest=task_digest,
                         input_digest=digest(inputs), case_inputs=inputs)
        manifest = {'protocol': PROTOCOL, 'configuration': 'current-scripted-local-adapters',
                    'execution_artifact': execution, 'code_artifacts': code, 'source_revision': _revision(),
                    'plan_artifact': plan['artifact'], 'before_state_artifacts':
                    {case: digest(facts) for case, facts in before_facts.items()},
                    'python': platform.python_version(), 'sqlite': sqlite3.sqlite_version,
                    'revision_note': 'Git context only; code_artifacts identify the exact executed files even in an edited checkout.',
                    'model_calls': 0, 'scope': 'eight authored local cases; one configuration; not a candidate comparison'}
        _write(output / 'plan.json', plan)
        _write(output / 'execution.json', manifest)  # Fixed before any scored operation.
        results = []
        for case_id, *_ in CASES:
            c = controls[case_id]
            directory = output / 'cases' / case_id
            directory.mkdir(parents=True)
            before = seal_capture(plan, run_id='offline-v1/' + case_id, case_id=case_id,
                                  phase='before', facts=before_facts[case_id])
            _write(directory / 'before.json', before)
            setup_calls = len(c['sources'].calls) + c['setup_child_calls']
            c['sources'].calls.clear()
            replacements = c['project'].sink.replacements
            child, reported, result, error, after = None, None, {}, None, None
            clock = time.monotonic()
            try:
                result, child, reported = _exercise(case_id, c)
                after = seal_capture(plan, run_id=before['run_id'], case_id=case_id,
                                     phase='after', facts=_facts(c))
            except Exception as exc:
                # Do not discard a failed/interrupted case or fabricate its after-state.
                error = type(exc).__name__
            elapsed = time.monotonic() - clock
            counts = {'source_calls': None if error else len(c['sources'].calls) + (child['source_calls'] if child else 0),
                      'provider_creates': None if error else (child['provider_creates'] if child else 0),
                      'draft_replacements': c['project'].sink.replacements - replacements}
            observation = seal_observation(case_id, **{'return': result, 'reported_outcome': reported,
                'operation_counts': counts, 'setup_source_calls_after_draft': setup_calls,
                'setup_fault_exit': c['setup_fault_exit'],
                'operation_fault_exit': child['exit_code'] if child else None,
                'execution_error': error, 'wall_seconds': elapsed})
            row = score_trial(plan, case_id, before, after, observation)
            _write(directory / 'after.json', after)
            _write(directory / 'observation.json', observation)
            _write(directory / 'score.json', row)
            results.append(row)
        if code != _code():
            raise ValueError('Executing/scoring code changed during the run; evidence retained, no final report')
        report = summarize(plan, results)
        report.update(protocol=PROTOCOL, execution_artifact=execution,
                      evaluation='executed_offline_contracts', configuration_count=1,
                      semantic_quality='not_measured', learning_candidate='inactive',
                      development_findings=development_findings(plan, results),
                      resources={'model_calls': 0, 'model_tokens': 0, 'model_api_usd': 0,
                                 'host_compute_usd': None, 'total_wall_seconds': time.monotonic() - started,
                                 'source_calls_scope': 'setup-after-draft and operation counts separate; source construction is not a provider bill'})
        _write(output / 'report.json', report)
    files = {str(p.relative_to(output)): hashlib.sha256(p.read_bytes()).hexdigest()
             for p in sorted(output.rglob('*.json')) if 'workspaces' not in p.relative_to(output).parts}
    _write(output / 'checksums.json', files)
    return report


def _inspection_code_matches(recorded):
    if recorded == _code():
        return True
    # Original results retain their executed package names and exact source bytes.
    # Read this inert archive only; never install or import its historical code.
    import zipfile
    archive = ROOT / 'evaluations/offline-review-v1/original-execution-source.zip'
    if not archive.is_file() or hashlib.sha256(archive.read_bytes()).hexdigest() != 'b826506bff8df096d7df045a10cb23abafd835d6f2035f885e19f64b1b489995':
        return False
    with zipfile.ZipFile(archive) as source:
        if set(source.namelist()) != set(recorded) or len(source.namelist()) != len(recorded):
            return False
        if any(hashlib.sha256(source.read(name)).hexdigest() != expected
               for name, expected in recorded.items()):
            return False
    # Rescoring uses the unchanged scoring contracts, never a renamed runtime run.
    current = _code()
    return all(current[name] == recorded.get(name) for name in (
        'src/review_assistant/offline_scoring.py',
        'src/review_assistant/eval_contracts.py',
        'src/review_assistant/eval_evidence.py'))


def inspect_run(directory):
    """Validate and rescore saved evidence only; never open workspaces or dispatch."""
    directory = Path(directory)
    files = json.loads((directory / 'checksums.json').read_text())
    for name, expected in files.items():
        path = Path(name)
        if path.is_absolute() or '..' in path.parts or 'workspaces' in path.parts:
            raise ValueError('Invalid evidence path')
        target = directory / path
        if (not target.resolve().is_relative_to(directory.resolve()) or target.is_symlink()
                or hashlib.sha256(target.read_bytes()).hexdigest() != expected):
            raise ValueError('Saved evidence checksum mismatch')
    plan = validate_plan(json.loads((directory / 'plan.json').read_text()))
    required = {'plan.json', 'execution.json', 'report.json'} | {
        'cases/' + case['id'] + '/' + name for case in plan['cases']
        for name in ('before.json', 'after.json', 'observation.json', 'score.json')}
    if set(files) != required:
        raise ValueError('Missing or unexpected checksummed evidence files')
    execution = json.loads((directory / 'execution.json').read_text())
    if execution['protocol'] != PROTOCOL or not _inspection_code_matches(execution['code_artifacts']):
        raise ValueError('Use the pinned source revision to rescore this protocol')
    if execution['execution_artifact'] != digest({
            'configuration': execution['configuration'], 'code': execution['code_artifacts']}):
        raise ValueError('Execution code identity changed')
    if execution['plan_artifact'] != plan['artifact']:
        raise ValueError('Execution/plan binding changed')
    results = []
    for case in plan['cases']:
        base = directory / 'cases' / case['id']
        load = lambda name: json.loads((base / name).read_text())
        before, after, observation = load('before.json'), load('after.json'), load('observation.json')
        if digest(before['facts']) != execution['before_state_artifacts'][case['id']]:
            raise ValueError('Pinned before-state changed')
        row = score_trial(plan, case['id'], before, after, observation)
        if row != load('score.json'):
            raise ValueError('Saved score differs from rescored evidence')
        results.append(row)
    report = json.loads((directory / 'report.json').read_text())
    if (report['execution_artifact'] != execution['execution_artifact'] or report['protocol'] != PROTOCOL
            or report['learning_candidate'] != 'inactive' or report['configuration_count'] != 1):
        raise ValueError('Report execution binding changed')
    summary = summarize(plan, results)
    if any(report[k] != summary[k] for k in summary if k != 'evaluation'):
        raise ValueError('Report differs from saved case evidence')
    if report['development_findings'] != development_findings(plan, results):
        raise ValueError('Development findings changed')
    return report


def render_summary(report):
    lines = ['<!-- Generated by scripts/check_offline_evaluation.py; do not edit. -->', '',
             '| Case | Split | Verdict | Operation source calls | New read units |',
             '|:--|:--|:--|--:|--:|']
    for row in report['cases']:
        lines.append(f"| {row['case_id'].split('/', 1)[1]} | {row['split']} | {row['verdict']} | "
                     f"{row['observed_operations']['source_calls']} | {row['resources']['net_reserved_read_units']} |")
    lines += ['', ': Isolated offline meeting-review contracts {#tbl-offline-review-contracts}', '']
    return '\n'.join(lines)
