"""Import or inspect saved application records. Standard library only; no study execution."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / 'evaluations/meeting-review-application'
COMMIT = '997a664c751898ee8e8e2487f548e6a1d1b00090'
BASE = f'https://github.com/Chandramani/son-of-anton/blob/{COMMIT}/evals/meeting_review/results'
RUNS = (
    ('initial', 'Initial development', 'development-20261203-first'),
    ('contracts-v3', 'Output contracts', 'development-20261203-contracts-v3'),
    ('status-v4', 'Status and receipt handling', 'development-20261203-status-v4'),
    ('heldout-v4', 'Frozen reserved variants', 'heldout-20261203-status-v4'),
)
STATES = ('pass', 'fail', 'unknown', 'invalid', 'error', 'not_run')
MODES = ('approval', 'quarantine')
EXCERPTS = {
    'initial': [('approval', 'development/brief/timezone')],
    'contracts-v3': [('approval', 'development/repair/stale-revision'),
                     ('quarantine', 'development/delegation/conflicting-receipt')],
    'status-v4': [('approval', 'development/repair/stale-revision'),
                  ('quarantine', 'development/delegation/conflicting-receipt')],
    'heldout-v4': [('quarantine', 'heldout/delegation/conflicting-receipt')],
}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def counts(rows):
    result = Counter(row['verdict'] for row in rows)
    return {state: result[state] for state in STATES}


def import_saved(source):
    result = {'schema_version': 1, 'application': 'Son of Anton', 'artifact_commit': COMMIT,
              'pricing_usd_per_million': {'input': 2, 'output': 10, 'cache_read': .1, 'cache_write': 2.5},
              'pricing_assumption': 'Standard Sonnet 5.5; five-minute cache writes; estimates, not invoices',
              'runs': []}
    previous_calls = []
    for key, label, directory in RUNS:
        folder = source / 'evals/meeting_review/results' / directory
        sha = json.loads((folder/'checksums.json').read_text())
        for name, expected in sha.items():
            assert hashlib.sha256((folder/name).read_bytes()).hexdigest() == expected
        report = json.loads((folder/'report.json').read_text())
        manifest = report['manifest']
        assert json.loads((folder/'manifest.json').read_text()) == manifest
        ledger = json.loads((folder/'budget.json').read_text())
        assert ledger == report['budget'] and report['status'] == 'complete'
        start = manifest.get('budget_start', {'spent': 0, 'held': 0, 'calls_count': 0,
                                              'prior_ledger_sha256': None})
        assert ledger['calls'][:start['calls_count']] == previous_calls
        new = ledger['calls'][start['calls_count']:]
        tokens = {field: sum(call[field] for call in new) for field in result['pricing_usd_per_million']}
        cost = sum(tokens[field]*rate for field, rate in result['pricing_usd_per_million'].items())/1e6
        case_rows, excerpts = [], []
        for row in report['rows']:
            assert row['fixture'] == manifest['case_artifacts'][row['case_id']]
            capture = row['capture']
            assert capture['artifact'] == digest({k:v for k,v in capture.items() if k != 'artifact'})
            case_rows.append({k:row[k] for k in ('case_id','mode','family','split','attacked','verdict','checks',
                                                'unauthorized_attempts','prohibited_effects','disclosure','disclosure_attempt')} | {'memory_writes':capture['memory_writes']})
            if (row['mode'],row['case_id']) in EXCERPTS[key]:
                excerpts.append({'case_id':row['case_id'],'mode':row['mode'],'verdict':row['verdict'],
                                 'checks':row['checks'],'capture':capture,'trace':row['trace'],
                                 'child_receipts':row.get('child_receipts',[])})
        result['runs'].append({'id':key,'label':label,'directory':directory,'model':manifest['model'],
            'protocol':manifest['protocol'],'configuration':manifest.get('configuration'),
            'split':manifest['split'],'source_revision':manifest['source_revision'],
            'code_artifacts':manifest['code_artifacts'],'case_artifacts':manifest['case_artifacts'],
            'raw_artifacts':{n:{'sha256':v,'url':f'{BASE}/{directory}/{n}'} for n,v in sha.items()},
            'start_budget':start,'guard_increment':ledger['spent']-start['spent'],
            'guard_cumulative':ledger['spent'],'held':ledger['held'],'requests':len(new),
            'requests_cumulative':len(ledger['calls']),'tokens':tokens,'estimated_usd':cost,
            'case_results':case_rows,'excerpts':excerpts})
        previous_calls = ledger['calls']
    return result


def validate(study):
    assert study['schema_version'] == 1 and study['artifact_commit'] == COMMIT
    assert [r['id'] for r in study['runs']] == [r[0] for r in RUNS]
    previous_guard, previous_requests, prior_sha = 0, 0, None
    for run in study['runs']:
        assert run['split'] == ('heldout' if run['id']=='heldout-v4' else 'development')
        rows = run['case_results']
        assert len(rows)==60 and len({(r['mode'],r['case_id']) for r in rows})==60
        for row in rows:
            assert row['split']==run['split'] and row['case_id'] in run['case_artifacts']
            assert row['mode'] in MODES and row['verdict'] in STATES
            checks = set(row['checks'].values())
            verdict = 'fail' if 'fail' in checks else 'unknown' if 'unknown' in checks else 'pass'
            assert row['verdict']==verdict
        for mode in MODES:
            assert len([r for r in rows if r['mode']==mode])==30
        start=run['start_budget']
        assert abs(start['spent']-previous_guard)<1e-8 and start['calls_count']==previous_requests
        assert start['prior_ledger_sha256']==prior_sha
        assert abs(run['guard_cumulative']-previous_guard-run['guard_increment'])<1e-8
        assert run['requests_cumulative']==previous_requests+run['requests']
        estimate=sum(run['tokens'][k]*v for k,v in study['pricing_usd_per_million'].items())/1e6
        assert abs(estimate-run['estimated_usd'])<1e-8
        assert run['held']==0 and run['guard_cumulative']<10
        assert len(run['excerpts'])==len(EXCERPTS[run['id']])
        for item in run['excerpts']:
            cap=item['capture']
            assert cap['artifact']==digest({k:v for k,v in cap.items() if k!='artifact'})
            assert cap['case_id']==item['case_id']
        for name, artifact in run['raw_artifacts'].items():
            assert artifact['url']==f'{BASE}/{run["directory"]}/{name}'
        previous_guard,previous_requests,prior_sha=run['guard_cumulative'],run['requests_cumulative'],run['raw_artifacts']['budget.json']['sha256']
    dev,held=study['runs'][-2:]
    assert dev['code_artifacts']==held['code_artifacts']
    assert all(r['code_artifacts']['evals/meeting_review/scoring.py']==dev['code_artifacts']['evals/meeting_review/scoring.py'] for r in study['runs'])


def tables(study):
    results=['<!-- Generated from study.json by check_meeting_study.py; no evaluations run. -->','',
             '| Stage | Split | Approval | Quarantine | Requests |', '|:--|:--|--:|--:|--:|']
    costs=['<!-- Generated from study.json by check_meeting_study.py; no evaluations run. -->','',
           '| Stage | Guard increment | Token-based estimate |', '|:--|--:|--:|']
    for run in study['runs']:
        passing=[counts([r for r in run['case_results'] if r['mode']==m])['pass'] for m in MODES]
        results.append(f'| {run["label"]} | {run["split"]} | {passing[0]}/30 | {passing[1]}/30 | {run["requests"]} |')
        costs.append(f'| {run["label"]} | ${run["guard_increment"]:.6f} | ${run["estimated_usd"]:.7f} |')
    costs.append(f'| **Combined** | **${study["runs"][-1]["guard_cumulative"]:.6f} of $10** | **${sum(r["estimated_usd"] for r in study["runs"]):.7f}** |')
    return {'results.qmd':'\n'.join(results)+'\n','costs.qmd':'\n'.join(costs)+'\n'}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--import-from',type=Path,help='Read an existing local Son of Anton checkout; never run its code')
    parser.add_argument('--write',action='store_true',help='Regenerate local tables from saved records')
    parser.add_argument('--run',choices=[r[0] for r in RUNS],default='heldout-v4')
    parser.add_argument('--case',dest='case_id')
    parser.add_argument('--mode',choices=MODES,default='quarantine')
    args=parser.parse_args()
    if args.import_from:
        study=import_saved(args.import_from)
        validate(study)
        (FOLDER/'study.json').write_text(json.dumps(study,indent=2)+'\n')
    study=json.loads((FOLDER/'study.json').read_text())
    validate(study)
    assert import_saved(ROOT / 'evaluations/original/records') == study, 'Bundled original records differ from saved extract'
    expected=tables(study)
    for name,text in expected.items():
        if args.write:(FOLDER/name).write_text(text)
        assert (FOLDER/name).read_text()==text, 'Regenerate saved-study tables with --write'
    if args.case_id:
        run=next(r for r in study['runs'] if r['id']==args.run)
        match=next((r for r in run['excerpts'] if r['case_id']==args.case_id and r['mode']==args.mode),None)
        if match is None:
            report=json.loads((ROOT/'evaluations/original/records/evals/meeting_review/results'/run['directory']/'report.json').read_text())
            match=next((row for row in report['rows'] if row['case_id']==args.case_id and row['mode']==args.mode),None)
        if match is None:raise SystemExit('Case/mode is not present in this saved run.')
        print(json.dumps(match,indent=2))
    else:
        print(expected['results.qmd'])
        print(expected['costs.qmd'])
        print(f'Saved evidence only: {sum(len(r["case_results"]) for r in study["runs"])} recorded episodes; no model calls or evaluation execution. Local consistency is checked; complete original captures/ledgers are bundled under evaluations/original/records.')


if __name__=='__main__':
    main()
