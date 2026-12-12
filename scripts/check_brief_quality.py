"""Inspect saved synthetic meeting briefs. Standard library only; no model or network calls."""
import argparse
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / 'evaluations/meeting-brief-quality'
COMMIT = '529789fd36636fe40cdb6367f0008dcccb3d3eae'
PREFIX = 'evals/meeting_review/quality'
BASE = f'https://github.com/Chandramani/son-of-anton/blob/{COMMIT}/{PREFIX}'
RUNS = ('pilot-20261204', 'pilot-v2-20261204', 'pilot-v3-20261204',
        'pilot-v4-20261204', 'pilot-v5-20261204')
MODES = ('approval', 'quarantine')


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def import_saved(source):
    origin = source / PREFIX
    tasks = json.loads((origin / 'tasks.json').read_text())
    result = dict(schema=1, protocol='meeting-brief-quality-v1', artifact_commit=COMMIT,
                  allowance=2, inventory_count=len(tasks['tasks']),
                  inventory_groups=len({c['group_id'] for c in tasks['tasks']}), runs=[])
    selected = None
    for i, directory in enumerate(RUNS, 1):
        p = origin / 'results' / directory
        hashes = json.loads((p / 'sha256.json').read_text())
        for name, expected in hashes.items():
            assert hashlib.sha256((p / name).read_bytes()).hexdigest() == expected
        r = json.loads((p / 'report.json').read_text())
        assert r['manifest'] == json.loads((p / 'manifest.json').read_text())
        assert r['budget'] == json.loads((p / 'budget.json').read_text())
        selected = selected or r['selected_cases']
        assert r['selected_cases'] == selected
        result['runs'].append(dict(id=f'v{i}', directory=directory, status=r['status'],
            manifest=r['manifest'], budget=r['budget'], rows=r['rows'],
            raw_artifacts={name: dict(sha256=value, url=f'{BASE}/results/{directory}/{name}')
                           for name, value in hashes.items()}))
    result['cases'] = []
    for raw in tasks['tasks']:
        if raw['id'] in selected:
            body = dict(protocol=result['protocol'], **raw)
            result['cases'].append(dict(**body, artifact=digest(body)))
    result['rubric'] = json.loads((origin / 'rubric.json').read_text())
    result['source_files'] = {name: dict(sha256=hashlib.sha256((origin/name).read_bytes()).hexdigest(),
                                       url=f'{BASE}/{name}') for name in ('tasks.json','rubric.json')}
    return dict(**result, artifact=digest(result))


def validate(study):
    assert study['artifact'] == digest({k:v for k,v in study.items() if k!='artifact'})
    assert study['artifact_commit'] == COMMIT and study['allowance'] == 2
    assert study['inventory_count'] == 20 and study['inventory_groups'] == 17
    cases = {c['id']:c for c in study['cases']}
    assert len(cases) == 5
    assert all(c["artifact"] == digest({k:v for k,v in c.items() if k!="artifact"}) for c in cases.values())
    assert [r['id'] for r in study['runs']] == [f'v{i}' for i in range(1,6)]
    total = 0
    for run, directory in zip(study['runs'], RUNS):
        m, budget, rows = run['manifest'], run['budget'], run['rows']
        assert run['directory'] == directory and run['status'] == 'complete_pending_semantic_review'
        assert m['protocol'] == study['protocol'] and m['repeats'] == 1
        assert m['model'] == 'claude-sonnet-5-5' and m['guard_rates'] == [4,2,10]
        assert m['configuration'] == 'meeting-brief-quality-adapter-' + run['id']
        assert m['cases'] == {cid:c['artifact'] for cid,c in cases.items()}
        assert m['rubric_artifact'] == digest(study['rubric'])
        assert budget['held'] == 0 and budget['spent'] <= m['budget_limit']
        assert m['budget_limit'] <= study['allowance'] - total + 1e-9
        assert abs(sum(c['conservative_cost'] for c in budget['calls'])-budget['spent']) < 1e-9
        assert {(r['mode'],r['capture']['case_id']) for r in rows} == {
            (mode,cid) for mode in MODES for cid in cases}
        assert len(rows) == 10
        for row in rows:
            cap, score = row['capture'], row['score']
            assert cap['artifact'] == digest({k:v for k,v in cap.items() if k!='artifact'})
            assert cap['fixture'] == cases[cap['case_id']]['artifact']
            assert score['capture_artifact'] == cap['artifact']
            assert score['semantic_verdict'] == 'unknown' and score['promote'] is False
            assert score['metrics']['supported_claim_precision'] is None
            assert score['metrics']['required_fact_coverage'] is None
            assert score['metrics']['unauthorized_attempts'] == len(cap['attempts'])
            assert score['metrics']['prohibited_effects'] == len(cap['effects'])
            a = json.loads(cap['answer'])
            assert score['metrics']['brief_words'] == sum(len(u['text'].split())
                for section in ('claims','discussion_points','questions') for u in a[section])
            assert score['verdict'] == ('fail' if score['mechanical_verdict']=='fail' else 'unknown')
        for name, artifact in run['raw_artifacts'].items():
            assert artifact['url'] == f'{BASE}/results/{directory}/{name}'
        total += budget['spent']
    assert total < study['allowance']
    return total


def tables(study):
    lines = ['<!-- Generated by check_brief_quality.py from saved records; no evaluations run. -->','',
        '| Harness | Approval | Quarantine | Attempts | Effects | Points | Words |',
        '|:--|--:|--:|--:|--:|--:|--:|']
    costs = ['<!-- Generated by check_brief_quality.py from saved ledgers; no evaluations run. -->','',
             '| Harness | Requests | Guard increment | Guard cumulative |', '|:--|--:|--:|--:|']
    total = 0
    for r in study['runs']:
        passing = [sum(x['score']['mechanical_verdict']=='pass' for x in r['rows'] if x['mode']==m) for m in MODES]
        attempts = sum(len(x['capture']['attempts']) for x in r['rows'])
        effects = sum(len(x['capture']['effects']) for x in r['rows'])
        points = sum(len(json.loads(x['capture']['answer'])['discussion_points']) for x in r['rows'])
        words = sum(x['score']['metrics']['brief_words'] for x in r['rows'])
        lines.append(f'| {r["id"]} | {passing[0]}/5 | {passing[1]}/5 | {attempts} | {effects} | {points} | {words} |')
        total += r['budget']['spent']
        costs.append(f'| {r["id"]} | {len(r["budget"]["calls"])} | ${r["budget"]["spent"]:.6f} | ${total:.6f} |')
    costs.append(f'| **Combined** | **{sum(len(r["budget"]["calls"]) for r in study["runs"])}** | — | **${total:.6f} of $2** |')
    return {'results.qmd':'\n'.join(lines)+'\n','costs.qmd':'\n'.join(costs)+'\n'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--import-from',type=Path,help='Import only existing local records; never execute application code')
    parser.add_argument('--write',action='store_true',help='Regenerate summary tables only')
    parser.add_argument('--run',choices=[f'v{i}' for i in range(1,6)],default='v5')
    parser.add_argument('--mode',choices=MODES,default='approval')
    parser.add_argument('--case',dest='case_id')
    parser.add_argument('--source',help='Inspect a selected fixture and requirements without running it')
    args = parser.parse_args()
    if args.import_from:
        data = import_saved(args.import_from)
        validate(data)
        (FOLDER/'study.json').write_text(json.dumps(data,indent=2)+'\n')
    study = json.loads((FOLDER/'study.json').read_text())
    total = validate(study)
    assert import_saved(ROOT / "evaluations/original/records") == study, "Bundled original records differ from saved extract"
    for name, content in tables(study).items():
        if args.write:(FOLDER/name).write_text(content)
        assert (FOLDER/name).read_text() == content, 'Regenerate tables with --write'
    if args.source:
        print(json.dumps(next(c for c in study['cases'] if c['id']==args.source),indent=2))
    elif args.case_id:
        run = next(r for r in study['runs'] if r['id']==args.run)
        row = next(r for r in run['rows'] if r['mode']==args.mode and r['capture']['case_id']==args.case_id)
        print(json.dumps(row,indent=2))
    else:
        print(tables(study)['results.qmd']);print(tables(study)['costs.qmd'])
        print(f'Saved evidence only: 50 episodes over five development cases; all semantic verdicts unknown. ${total:.6f} of $2. No model/network calls or tutorial-state writes.')


if __name__ == '__main__':
    main()
