import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / '.artifacts'
SLUGS = {
    'aws': 'ingress-drift secret-cutover checkpoint-restart maintenance-gate log-forensics'.split(),
    'gcp': 'manifest-race page-routing key-rotation missing-signal broken-pager'.split(),
    'azure': 'leader-lease lost-receipt maintenance-budget private-dns-drift vault-recovery'.split(),
}
LARGE = ('aws-release-guard', 'gcp-burn-rate', 'azure-repair-queue', 'multicloud-continuity')


def entries(base=ROOT):
    actual = json.loads((base / 'catalog.json').read_text())
    expected = [(f'{p}-{n:02}', f'{p}-sre-labs', 'labs/' + slug, [p], 'pod')
                for p, slugs in SLUGS.items() for n, slug in enumerate(slugs, 1)]
    expected += [(name, name, '.', list(SLUGS) if name == LARGE[-1] else [name.split('-')[0]], 'kind')
                 for name in LARGE]
    if not isinstance(actual, list) or len(actual) != len(expected):
        raise ValueError('catalog.json: expected 19 projects')
    for row, want in zip(actual, expected):
        if not isinstance(row, dict) or tuple(row.get(k) for k in ('id','repo','path','providers','runtime')) != want or not row.get('title'):
            raise ValueError(f'catalog.json: invalid or duplicate entry; expected {want[0]}')
    return actual


def project(row, base=ROOT):
    repo = base.parent / row['repo']
    tree = repo / row['path']
    if tree.resolve() != tree or not tree.is_relative_to(repo) or not tree.is_dir():
        raise ValueError(f"missing or unsafe checkout: {row['repo']}/{row['path']}")
    for f in (repo/'uv.lock', repo/'pyproject.toml', tree/'infra/main.tf', tree/'src/drill.py'):
        if f.resolve() != f or not f.is_file():
            raise ValueError(f'missing or unsafe file: {f.relative_to(base.parent)}')
    return tree
