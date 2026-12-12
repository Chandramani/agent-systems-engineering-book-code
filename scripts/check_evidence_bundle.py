"""Inspect inert historical evidence without imports, credentials or network access."""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def sha(data):
    return hashlib.sha256(data).hexdigest()


def local(root, name):
    path = PurePosixPath(name)
    if path.is_absolute() or not path.parts or '..' in path.parts or '\\' in name:
        raise ValueError('Unsafe evidence path')
    target = root / name
    if target.is_symlink() or not target.resolve().is_relative_to(root.resolve()):
        raise ValueError('Evidence must stay inside the bundle')
    return target


def verify(root=ROOT):
    bundle = root / 'evaluations/original'
    data = json.loads((bundle / 'manifest.json').read_text())
    if data['schema'] != 1:
        raise ValueError('Unsupported evidence manifest')
    for name, expected in data['files'].items():
        if sha(local(bundle, name).read_bytes()) != expected:
            raise ValueError('Changed historical record: ' + name)
    for name, expected in data['injection_files'].items():
        if sha(local(root / 'evaluations/prompt-injection', name).read_bytes()) != expected:
            raise ValueError('Changed historical injection evidence: ' + name)
    for key, snapshot in data['snapshots'].items():
        path = local(bundle, snapshot['path'])
        if sha(path.read_bytes()) != snapshot['sha256']:
            raise ValueError('Changed source archive: ' + key)
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            if len(set(names)) != len(names) or set(names) != set(snapshot['files']):
                raise ValueError('Unexpected source archive inventory')
            for name in names:
                local(bundle, name)  # Validate names without extracting anything.
                mode = archive.getinfo(name).external_attr >> 16
                if mode & 0o170000 == 0o120000:
                    raise ValueError('Source symlinks are not allowed')
                if sha(archive.read(name)) != snapshot['files'][name]:
                    raise ValueError('Changed archived source: ' + name)
    for study in data['studies'].values():
        for run in study['runs'].values():
            report = json.loads(local(bundle, run['directory'] + '/report.json').read_text())
            recorded = report['manifest']
            if recorded['source_revision'] != run['source_revision'] or recorded['code_artifacts'] != run['code_artifacts']:
                raise ValueError('Bundle index differs from original execution manifest')
            snapshot = data['snapshots'][run['source_revision']]
            for name, expected in run['code_artifacts'].items():
                if snapshot['files'].get(name) != expected:
                    raise ValueError('Source does not match recorded execution code')
    expected = {'manifest.json', 'README.md'} | set(data['files']) | {
        snapshot['path'] for snapshot in data['snapshots'].values()}
    actual = {str(p.relative_to(bundle)) for p in bundle.rglob('*') if p.is_file()}
    if actual != expected:
        raise ValueError('Unlisted or missing evidence files')
    return {'status': 'verified', 'original_records': len(data['files']),
            'injection_records': len(data['injection_files']),
            'source_snapshots': len(data['snapshots']), 'execution': 'none',
            'model_calls': 0, 'limits': data['limits']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--list', action='store_true', help='List locally included execution snapshots')
    args = parser.parse_args()
    print(json.dumps(verify(), indent=2))
    if args.list:
        data = json.loads((ROOT/'evaluations/original/manifest.json').read_text())
        for name, snapshot in data['snapshots'].items():
            print(name, snapshot['path'], snapshot['role'])


if __name__ == '__main__':
    main()
