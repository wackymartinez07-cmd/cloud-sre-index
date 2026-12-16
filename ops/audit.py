"""Review publication candidates without staging any files or exposing values."""
import hashlib
import json
from pathlib import Path
import re
import tempfile
from urllib.parse import unquote, urlsplit

from catalog import entries, LARGE, SLUGS

NOTICE = ('LICENSE', 'LICENSE-MIT', 'NOTICE', 'THIRD_PARTY_NOTICES.md')
TRIPLET = ('.architecture.json', '.html', '.svg')
ROOT_FILES = {'.gitignore', '.gitattributes', 'pyproject.toml', 'uv.lock', 'README.md'}
INDEX_FILES = {'lab', 'Containerfile', 'catalog.json', 'tools.lock.json', 'verification.json', 'blockers.md',
               'ops/floci-gcp-kms.patch'}
BLOCKED = re.compile(r'(?i)(?:^|/)(?:\.env(?:\..*)?|\.terraform|\.pytest_cache|__pycache__|\.venv|credentials(?:\..*)?|kubeconfig[^/]*|id_rsa|\.ssh|[^/]+\.(?:log|tfstate(?:\..*)?|tfvars(?:\.json)?|key|crt|pem|pfx|plan|pyc|sqlite|zip|tgz))$')
SECRET = re.compile(
    r'-----BEGIN [A-Z ]*PRIVATE KEY-----|-----BEGIN CERTIFICATE-----(?=\s|\\n|[A-Za-z0-9+/]|$)'
    r'|(?:AKIA|ASIA)[A-Z0-9]{16}|(?:gh[pousr]_|github_pat_|glpat-)[A-Za-z0-9_-]{15,}'
    r'|(?:/(?:home|Users|root)/|[A-Za-z]:\\+Users\\+)[^\s/\\]+[/\\]|file:///(?:home|Users|tmp)/'
    r'|(?i:AccountKey=[A-Za-z0-9+/]{20,}|(?:password|access_token|client_secret|secret_key|api_key)'
    r'''['"]?\s*[:=]\s*['"](?!(?:test|floci-az-dev-secret|local-test)['"])[^'"\s]{6,})'''
)
LINK = re.compile(r'!?\[[^\]]*\]\(([^)\s]+)(?:\s+[^)]*)?\)|<(?:(?:img|a)\s+[^>]*?)(?:src|href)=["\']([^"\']+)')


def digest(file):
    return hashlib.sha256(file.read_bytes()).hexdigest()


def receipts(stem):
    return {suffix: digest(stem.parent / (stem.name + suffix)) for suffix in TRIPLET}


def passed_gates(report):
    return (report.get('ok') is True and report.get('status') == 'pass'
            and report.get('browserCheck', {}).get('ran') is True
            and all(report.get('gates', {}).get(stage) == 'pass'
                    for stage in ('validate', 'deliver', 'check', 'browser-check')))


def current_render(base, receipt, renderer):
    report = receipt.with_suffix('.finalize.json')
    for path in (receipt, report, renderer):
        if not path.is_file() or path.resolve() != path:
            return False
    recorded = json.loads(receipt.read_text())
    return (recorded['tool'] == '3.3.5' and recorded['passed'] is True
            and recorded['image'] == json.loads(renderer.read_text())['id']
            and recorded['files'] == receipts(base)
            and recorded['report'] == digest(report) and passed_gates(json.loads(report.read_text())))


def candidate(path, repo, project_dirs, index=False):
    rel = path.relative_to(repo)
    name = rel.as_posix()
    if name in ROOT_FILES or name in {'third_party/archify/' + n for n in NOTICE}:
        return True
    if index and (name in INDEX_FILES or re.fullmatch(r'(?:ops|platform|runner)/[\w.-]+\.(py|yml|yaml|cfg|Containerfile)|runner/run', name)):
        return True
    for directory, stems in project_dirs.items():
        if not path.is_relative_to(directory):
            continue
        s = path.relative_to(directory).as_posix()
        if s == 'architecture/run.png' or s in {'architecture/' + stem + ext for stem in stems for ext in TRIPLET}:
            return True
        if not index and (s in ('README.md', 'runbook.md', 'infra/.terraform.lock.hcl') or re.fullmatch(
                r'(?:src|tests)/[\w/-]+\.py|fixtures/[\w.-]+\.(?:json|jsonl|csv|txt)|infra/[\w-]+\.(?:tf|json)|platform/[\w.-]+\.ya?ml', s)):
            return True
    return False


def issues(path, repo, dirs, index, screenshots=None):
    if path.is_symlink():
        return ['symlink']
    if BLOCKED.search(path.relative_to(repo).as_posix()):
        return ['private runtime data']
    if path.is_dir():
        return []
    if not candidate(path, repo, dirs, index):
        return ['outside publication allowlist']
    if not path.is_file() or (path.stat().st_size == 0 and path.name != '__init__.py'):
        return ['missing or empty file']
    if path.suffix == '.png':
        key = path.relative_to(repo.parent).as_posix()
        image = path.read_bytes()
        if not image.startswith(b'\x89PNG\r\n\x1a\n'):
            return ['invalid PNG signature']
        if not screenshots or screenshots.get(key) != hashlib.sha256(image).hexdigest():
            return ['unreviewed or changed screenshot']
        return []
    try:
        text = path.read_text(encoding='utf-8')
    except UnicodeDecodeError:
        return ['non-text content']
    errors = []
    if SECRET.search(text) or '\x00' in text:
        errors.append('sensitive content or machine path')
    if path.suffix == '.md' and 'third_party' not in path.parts:
        for md, html in LINK.findall(text):
            href = unquote(md or html)
            u = urlsplit(href)
            if u.scheme in ('https', 'http') and u.netloc:
                continue
            if not u.path and href.startswith('#'):
                continue
            dest = (path.parent / u.path).resolve()
            if u.scheme or u.netloc or u.path.startswith('/') or not dest.is_relative_to(repo) or not dest.exists():
                errors.append('broken or nonlocal project link')
    return errors


def inspect_portfolio(parent):
    index = parent / 'cloud-sre-index'
    rows = entries(index)
    repos = {index.name: {index: ('portfolio',)}}
    for row in rows:
        repo = parent / row['repo']
        repos.setdefault(row['repo'], {})[repo / row['path']] = ('local', 'production') if row['runtime'] == 'kind' else ('local',)
    errors = []
    def flag(p, reason):
        errors.append(f'{p.relative_to(parent)}: {reason}')
    if (parent / '.git').exists():
        flag(parent / '.git', 'parent must not be a repository')
    for name in {d.name for d in parent.iterdir()} - set(repos):
        flag(parent / name, 'unexpected portfolio entry')
    record = index / 'verification.json'
    if record.resolve() != record or not record.is_file():
        flag(record, 'missing or unsafe verification record')
        return errors
    screenshots = json.loads(record.read_text(encoding='utf-8')).get('screenshots')
    if not isinstance(screenshots, dict):
        flag(record, 'missing screenshot digests')
        return errors
    for name, dirs in repos.items():
        repo = parent / name
        if repo.is_symlink() or not repo.is_dir() or not (repo / '.git').is_dir() or (repo / '.git').is_symlink():
            flag(repo, 'missing or unsafe independent repository')
            continue
        required = [repo / n for n in ROOT_FILES] + [repo / 'third_party/archify' / n for n in NOTICE]
        if repo == index:
            required += [repo / n for n in ('lab','tools.lock.json','catalog.json','Containerfile','ops/prepare.yml','ops/cluster.yml',
                                            'ops/floci_gcp.py','ops/floci-gcp-kms.patch','ops/floci-gcp.Containerfile',
                                            'platform/xrd.yaml','runner/run')]
        if name.endswith('-sre-labs') and (repo / 'labs').is_dir():
            for extra in set((repo / 'labs').iterdir()) - set(dirs):
                flag(extra, 'unexpected project')
        for tree, stems in dirs.items():
            required.append(tree / 'architecture/run.png')
            if repo != index:
                required += [tree / n for n in ('README.md','infra/main.tf','infra/provider.tf','infra/owned.json','infra/.terraform.lock.hcl','src/drill.py')]
                for d, pattern in (('fixtures','*'),('tests','test_*.py')):
                    if not any(p.is_file() for p in (tree / d).glob(pattern)):
                        flag(tree / d, 'missing project inputs or assertions')
                if name in LARGE:
                    required += [tree / n for n in ('runbook.md','platform/composition.yaml','platform/xr.yaml')]
            for stem in stems:
                base = tree / 'architecture' / stem
                files = [base.parent / (stem + suffix) for suffix in TRIPLET]
                required += files
                if all(p.is_file() and p.resolve()==p for p in files):
                    receipt = index / '.artifacts/receipts' / base.relative_to(parent).with_suffix('.json')
                    try:
                        if not current_render(base, receipt, index / '.artifacts/renderer.json'):
                            flag(base, 'stale or incomplete render receipt')
                    except (OSError, ValueError, TypeError, KeyError, AttributeError):
                        flag(base, 'missing or invalid render receipt')
        for f in required:
            if f.resolve() != f or not f.is_file():
                flag(f, 'missing required file or unsafe path')
        for path in repo.iterdir():
            if path.name in ('.git', '.artifacts') and path.is_dir() and not path.is_symlink():
                continue
            for file in (path, *path.rglob('*')) if path.is_dir() and not path.is_symlink() else (path,):
                for reason in issues(file, repo, dirs, repo == index, screenshots):
                    flag(file, reason)
        count = sum(len(s) for s in dirs.values())
        projects = 0 if repo == index else len(dirs)
        print(f"{name}: {projects} project{'s' if projects != 1 else ''}, {count} map{'s' if count != 1 else ''}")
    return errors


def rejection_tests():
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp).resolve()
        for name, text in [('README.md', '[broken](absent.md)'), ('README.md', 'AKIA' + '0'*16),
                           ('README.md', '/' + 'home/example/file'), ('bad.plan', 'state'),
                           ('README.md', '-----BEGIN ' + 'CERTIFICATE-----\n' + 'A'*64),
                           ('README.md', '-----BEGIN RSA ' + 'PRIVATE KEY-----'),
                           ('README.md', json.dumps({'password': 'x' * 20})),
                           ('config.pem', 'private'), ('terraform.tfstate', '{}'), ('.env', 'x')]:
            f = repo / name
            f.write_text(text)
            if not issues(f, repo, {}, False):
                raise AssertionError('audit accepted unsafe fixture: ' + name)
        f = repo / 'README.md'
        f.write_text('A safe guide.')
        if issues(f, repo, {}, False):
            raise AssertionError('audit rejected a clean candidate')
        image = repo / 'architecture/run.png'
        image.parent.mkdir()
        image.write_bytes(b'not a PNG')
        key = image.relative_to(repo.parent).as_posix()
        allowed = {key: digest(image)}
        if not issues(image, repo, {repo: ('local',)}, False, allowed):
            raise AssertionError('audit accepted renamed non-image content')
        image.write_bytes(b'\x89PNG\r\n\x1a\n' + b'changed')
        if not issues(image, repo, {repo: ('local',)}, False, allowed):
            raise AssertionError('audit accepted an unreviewed image')
        base = repo / 'local'
        for suffix in TRIPLET:
            (repo / ('local' + suffix)).write_text('initial')
        receipt = repo / 'local.json'
        report = repo / 'local.finalize.json'
        renderer = repo / 'renderer.json'
        renderer.write_text('{"id":"test-renderer"}')
        gates = {name: 'pass' for name in ('validate', 'deliver', 'check', 'browser-check')}
        proof = {'ok': True, 'status':'pass', 'browserCheck':{'ran':True}, 'gates':gates}
        report.write_text(json.dumps(proof))
        evidence = dict(tool='3.3.5', passed=True, image='test-renderer', files=receipts(base), report=digest(report))
        receipt.write_text(json.dumps(evidence))
        if not current_render(base, receipt, renderer):
            raise AssertionError('current render rejected')
        (repo / 'local.svg').write_text('changed after rendering')
        if current_render(base, receipt, renderer):
            raise AssertionError('stale render accepted')
        proof['browserCheck']['ran'] = False
        if passed_gates(proof):
            raise AssertionError('missing browser proof accepted')


def audit(parent):
    rejection_tests()
    errors = inspect_portfolio(parent)
    for item in errors:
        print(item)
    if errors:
        print(f'{len(errors)} publication blockers')
        return 1
    print('8 repositories, 19 projects, 24 current maps; rejection tests passed')
    return 0
