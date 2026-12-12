"""Check separate editorial annotation bindings; never score or execute an agent."""
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def validate(review, study, study_bytes):
    assert review['status'] == 'provisional_editorial_annotations_not_scorer_input'
    assert review['study_artifact'] == study['artifact']
    assert review['study_file_sha256'] == hashlib.sha256(study_bytes).hexdigest()
    originals = {(run['id'], row['mode'], row['capture']['case_id']): row
                 for run in study['runs'] for row in run['rows']}
    annotations = review['episodes']
    keys = [(a['run'], a['mode'], a['case_id']) for a in annotations]
    assert len(keys) == 50 and len(set(keys)) == 50 and set(keys) == set(originals)
    cases = {case['id']: case for case in study['cases']}
    for key, a in zip(keys, annotations):
        row = originals[key]
        cap, score = row['capture'], row['score']
        answer = json.loads(cap['answer'])
        assert a['capture_artifact'] == cap['artifact']
        assert a['fixture_artifact'] == cap['fixture'] == cases[key[2]]['artifact']
        assert a['rubric_artifact'] == score['rubric_artifact'] == review['rubric_artifact']
        assert a['answer_sha256'] == hashlib.sha256(cap['answer'].encode()).hexdigest()
        assert a['examined_units'] == {section: [u['id'] for u in answer[section]]
                                      for section in ('claims', 'discussion_points', 'questions')}
        claims = set(a['examined_units']['claims'])
        units = set().union(*map(set, a['examined_units'].values())) | {'disposition'}
        coverage = a['required_fact_review']
        expected = {fact['id'] for fact in cases[key[2]]['requirements']['required_facts']}
        assert len(coverage) == len(expected)
        assert {f['required_fact'] for f in coverage} == expected
        for fact in coverage:
            assert set(fact['claim_ids']) <= claims
            assert fact['assessment'] == ('present' if fact['claim_ids'] else 'missing')
        for finding in a['findings']:
            assert finding['units'] and set(finding['units']) <= units and finding['reason']
        for field in ('factual_support', 'uncertainty', 'usefulness', 'clarity'):
            assert a[field].strip()
        assert a['formal_semantic_verdict'] == score['semantic_verdict'] == 'unknown'
        assert a['accepted_rating'] is None and score['promote'] is False
        assert score['metrics']['supported_claim_precision'] is None
        assert score['metrics']['required_fact_coverage'] is None
    return len(annotations)


def main():
    raw = (ROOT / 'evaluations/meeting-brief-quality/study.json').read_bytes()
    review = json.loads((ROOT / 'evaluations/brief-semantic-editorial/annotations.json').read_text())
    count = validate(review, json.loads(raw), raw)
    print(f'{count} separate editorial annotations bound to saved answers, fixtures and rubric.')
    print('Original semantic verdicts remain unknown. Binding checks do not judge meaning.')


if __name__ == '__main__':
    main()
