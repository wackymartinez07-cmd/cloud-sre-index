import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile

from catalog import CACHE, ROOT, entries, project

LOCK = json.loads((ROOT / 'tools.lock.json').read_text())
MIRROR = CACHE / 'mirror/registry.opentofu.org/hashicorp'
VENV = CACHE / 'venv'
UV = CACHE / 'uv'


def environment():
    env = {k: os.environ[k] for k in ('PATH', 'XDG_RUNTIME_DIR', 'DBUS_SESSION_BUS_ADDRESS', 'HOME', 'USER', 'LANG') if k in os.environ}
    env.update(UV_PYTHON_INSTALL_DIR=str(CACHE / 'python'), UV_CACHE_DIR=str(CACHE / 'cache'),
               UV_PROJECT_ENVIRONMENT=str(VENV), UV_DEFAULT_INDEX='https://pypi.org/simple',
               PYTHONDONTWRITEBYTECODE='1', PYTHONNOUSERSITE='1', ANSIBLE_CONFIG=str(ROOT / 'ops/ansible.cfg'),
               ANSIBLE_HOME=str(CACHE / 'ansible'), ANSIBLE_LOCAL_TEMP=str(CACHE / 'tmp'),
               REGISTRY_AUTH_FILE=str(CACHE / 'empty-auth.json'))
    return env


def command(*args, capture=False, ok=(0,), env=None, timeout=600):
    result = subprocess.run([str(a) for a in args], env=env or environment(), timeout=timeout,
                            text=True, stdout=subprocess.PIPE if capture else None)
    if result.returncode not in ok:
        raise RuntimeError(f'{Path(args[0]).name} {args[1]} failed (exit {result.returncode})')
    return result.stdout.strip() if capture else result.returncode


def sha(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest() if hasattr(hashlib, 'file_digest') else hashlib.sha256(f.read()).hexdigest()


def fetch(name, path, spec=None):
    spec = spec or LOCK['files'][name]
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise RuntimeError(f'{name}: unsafe cache entry')
    if path.exists():
        if sha(path) != spec['sha256']:
            raise RuntimeError(f'{name}: cached SHA-256 mismatch')
        return False
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        partial = Path(tmp.name)
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(spec['url'], timeout=120) as stream:
                if not stream.url.startswith('https://'):
                    raise RuntimeError(f'{name}: insecure download')
                shutil.copyfileobj(stream, tmp)
            tmp.close()
            if sha(partial) != spec['sha256']:
                raise RuntimeError(f'{name}: download SHA-256 mismatch')
            partial.replace(path)
        except OSError as exc:
            raise RuntimeError(f'{name}: {exc}') from exc
        finally:
            partial.unlink(missing_ok=True)
    return True


def extract(name, archive, dest, member):
    with zipfile.ZipFile(archive) as z:
        match, = [n for n in z.namelist() if n.endswith(member)]
        data = z.read(match)
    return executable(name, data, dest)


def executable(name, data, dest):
    if dest.exists():
        if sha(dest) != hashlib.sha256(data).hexdigest():
            raise RuntimeError(f'{name}: executable differs from archive')
        return False
    dest.write_bytes(data)
    dest.chmod(0o755)
    return True


def bootstrap():
    CACHE.mkdir(mode=0o700, exist_ok=True)
    auth = CACHE / 'empty-auth.json'
    if not auth.exists():
        auth.write_text('{"auths":{}}')
    fetch('uv', CACHE / 'uv.whl')
    extract('uv', CACHE / 'uv.whl', UV, '/scripts/uv')
    command(UV, '--no-config', 'python', 'install', LOCK['python'], '--no-bin')
    command(UV, '--no-config', 'sync', '--locked', '--python', LOCK['python'], '--no-install-project', '--no-build')


def ansible(play, **values):
    command(VENV / 'bin/ansible-playbook', '-i', 'localhost,', '-c', 'local', ROOT / f'ops/{play}.yml',
            '-e', json.dumps(dict(ansible_connection='local', ansible_python_interpreter=str(VENV/'bin/python'), **values)), timeout=1800)


def prepare(row, tree):
    bootstrap()
    ansible('prepare', lab_id=row['id'])


def preflight(key):
    if os.geteuid() == 0 or platform.system() != 'Linux' or platform.machine() != 'x86_64':
        raise RuntimeError('requires non-root Linux amd64')
    if key == 'index' and shutil.which('chromium') and shutil.which('node'):
        return
    if command('podman', 'info', '--format', '{{.Host.Security.Rootless}} {{.Host.CgroupsVersion}}', capture=True) != 'true v2':
        raise RuntimeError('requires rootless Podman and cgroup v2')
    command('podman', 'unshare', 'true')


def provider(p):
    spec = LOCK['providers'][p]
    name, v = spec['name'], spec['version']
    archive = f'terraform-provider-{name}_{v}_linux_amd64.zip'
    return MIRROR / name / archive, dict(spec, url=f'https://github.com/opentofu/terraform-provider-{name}/releases/download/v{v}/{archive}')


def exists(image):
    return command('podman', 'image', 'exists', image, ok=(0, 1)) == 0


def pull(ref):
    changed = not exists(ref)
    if changed:
        command('podman', 'pull', '--platform', 'linux/amd64', ref)
    digests = json.loads(command('podman', 'image', 'inspect', '--format', '{{json .RepoDigests}}', ref, capture=True))
    if not any(d.endswith('@' + ref.split('@')[1]) for d in digests):
        raise RuntimeError(f'{ref}: image digest missing after pull')
    return changed


def inputs(row, tree):
    repo = ROOT.parent / row['repo']
    for name in ('pyproject.toml', 'uv.lock'):
        yield repo / name, name
    for name in ('tools.lock.json', 'Containerfile', 'ops/setup_lab.py'):
        yield ROOT / name, name
    for directory, dest in [(ROOT / 'runner', 'runner')] + [(tree / n, 'project/' + n) for n in ('src','infra','tests','fixtures')]:
        if directory.is_symlink() or not directory.is_dir():
            raise ValueError(f'unsafe or missing source: {directory.name}')
        for f in sorted(directory.rglob('*')):
            if f.is_symlink():
                raise ValueError(f'symlink in build input: {f.name}')
            if f.is_dir() or '__pycache__' in f.parts:
                continue
            if f.suffix not in ('.py','.tf','.json','.hcl','.txt','.csv','.jsonl') and f.name != 'run':
                raise ValueError(f'unexpected build input: {f.name}')
            yield f, dest + '/' + str(f.relative_to(directory))


def image(row, tree):
    digest = hashlib.sha256(json.dumps(row, sort_keys=True).encode())
    for f, dest in inputs(row, tree):
        digest.update(dest.encode() + b'\0' + sha(f).encode())
    return 'localhost/sre-' + row['id'] + ':' + digest.hexdigest()[:32]


def build(row, tree):
    ref = image(row, tree)
    if exists(ref):
        return False
    with tempfile.TemporaryDirectory(dir=CACHE) as tmp:
        path = Path(tmp)
        for source, dest in inputs(row, tree):
            if dest.startswith(('project/', 'runner/')) or dest == 'Containerfile':
                (path / dest).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, path / dest)
        shutil.copyfile(CACHE / 'tofu', path / 'tofu')
        for p in row['providers']:
            archive, _ = provider(p)
            target = path / archive.relative_to(CACHE)
            target.parent.mkdir(parents=True, exist_ok=True)
            os.link(archive, target)
        repo = ROOT.parent / row['repo']
        req = path / 'requirements.txt'
        command(UV, '--no-config', 'export', '--project', repo, '--locked', '--no-dev', '--no-emit-project', '--output-file', req, capture=True)
        command(UV, '--no-config', 'pip', 'install', '--target', path / 'deps', '--require-hashes', '--only-binary', ':all:',
                '--python-version', '3.13', '--python-platform', 'x86_64-manylinux_2_36', '-r', req)
        req.unlink()
        command('podman', 'build', '--quiet', '--pull=never', '--network=none', '--http-proxy=false', '--build-arg',
                'BASE=' + LOCK['base'], '--tag', ref, path)
    return True


def stage(row, tree):
    if row['id'] == 'index':
        from diagrams import prepare_archify
        return prepare_archify()
    changed = fetch('tofu', CACHE / 'tofu.zip')
    changed |= extract('tofu', CACHE / 'tofu.zip', CACHE / 'tofu', 'tofu')
    for p in row['providers']:
        path, spec = provider(p)
        changed |= fetch(spec['name'], path, spec)
        changed |= pull(LOCK['emulators'][p]['image'])
    if 'gcp' in row['providers']:
        from floci_gcp import prepare_gcp
        changed |= prepare_gcp()
    changed |= pull(LOCK['base'])
    if row['runtime'] == 'kind':
        for name in ('kubectl', 'kind', 'helm', 'chart'):
            filename = {'helm':'helm.tgz', 'chart':'crossplane-2.5.0.tgz'}.get(name, name)
            changed |= fetch(name, CACHE / filename)
            if name in ('kubectl', 'kind'):
                (CACHE / name).chmod(0o755)
        with tarfile.open(CACHE / 'helm.tgz') as tar:
            changed |= executable('helm', tar.extractfile('linux-amd64/helm').read(), CACHE / 'helm')
        changed |= pull(LOCK['node'])
    return build(row, tree) or changed


if __name__ == '__main__':
    op, key = sys.argv[1:]
    if op == 'preflight':
        preflight(key)
    else:
        row = {'id': 'index'} if key == 'index' else next(r for r in entries() if r['id'] == key)
        if stage(row, ROOT if key == 'index' else project(row)):
            print('STAGED')
