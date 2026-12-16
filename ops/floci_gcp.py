"""Build a local Floci GCP derivative. Never substitute the unmodified image."""
import hashlib
import json
from pathlib import Path
import tarfile
import tempfile

from catalog import CACHE, ROOT
from setup_lab import LOCK, command, exists, fetch, pull, sha

BASE = LOCK['emulators']['gcp']
BUILD = LOCK['gcpBuild']
PATCH = ROOT / 'ops/floci-gcp-kms.patch'
RECIPE = ROOT / 'ops/floci-gcp.Containerfile'
WORK = CACHE / 'floci-gcp-kms'


def identity():
    inputs = (BASE['image'], BUILD, sha(PATCH), sha(RECIPE), sha(Path(__file__)))
    key = hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()
    return 'localhost/sre-gcp:' + key[:32], WORK / (key + '.iid')


def verified_image():
    tag, receipt = identity()
    if not receipt.is_file() or receipt.resolve() != receipt or not exists(tag):
        raise RuntimeError('missing local KMS build; run ./lab prepare for this project')
    actual = command('podman', 'image', 'inspect', tag, '--format', '{{.Id}}', capture=True)
    if actual.removeprefix('sha256:') != receipt.read_text().strip().removeprefix('sha256:'):
        raise RuntimeError('local Floci GCP image differs from the build receipt')
    return 'sha256:' + actual.removeprefix('sha256:')


def compile_native(path):
    with tarfile.open(WORK / 'source.tar.gz') as tar:
        tar.extractall(path, filter='data')
    with tarfile.open(WORK / 'maven.tar.gz') as tar:
        tar.extractall(path, filter='data')
    source, = path.glob('floci-gcp-*')
    maven, = path.glob('apache-maven-*')
    command('patch', '--batch', '--forward', '--fuzz=0', '-p1', '-d', source, '-i', PATCH)
    # The compiler sees only public build inputs and its own dependency cache.
    repo = WORK / 'maven'
    repo.mkdir(exist_ok=True)
    if repo.resolve() != repo:
        raise ValueError('unsafe Maven cache')
    command('podman', 'run', '--rm', '--pull=never', '--http-proxy=false', '--cap-drop=all',
            '--security-opt=no-new-privileges', '--userns=keep-id:uid=1001,gid=1001', '--user=1001:1001',
            '-v', f'{path}:/project:Z', '-v', f'{repo}:/maven:Z', '-w', f'/project/{source.name}',
            '--env', 'MAVEN_OPTS=-Duser.home=/project -Xmx4g', '--entrypoint', f'/project/{maven.name}/bin/mvn',
            BUILD['builder'], '-B', '-C', '-ntp', '-l', '/maven/build.log', '-Dmaven.repo.local=/maven/repository',
            '-Dtest=CloudKmsServiceTest,CloudKmsRestIntegrationTest,CloudKmsGrpcIntegrationTest',
            '-Dnative', '-Dquarkus.native.additional-build-args-append=-march=x86-64-v2,-J-Xmx14g',
            'package', timeout=1500)
    runtime = path / 'runtime'
    runtime.mkdir()
    binary, = (source / 'target').glob('*-runner')
    binary.rename(runtime / 'application')
    (source / 'LICENSE').rename(runtime / 'LICENSE')
    return runtime


def prepare_gcp():
    WORK.mkdir(mode=0o700, exist_ok=True)
    if WORK.resolve() != WORK:
        raise ValueError('unsafe Floci GCP cache')
    tag, receipt = identity()
    if exists(tag):
        verified_image()
        return False
    pull(BUILD['builder'])
    fetch('Floci GCP source', WORK / 'source.tar.gz', BUILD['source'])
    fetch('Apache Maven', WORK / 'maven.tar.gz', BUILD['maven'])
    with tempfile.TemporaryDirectory(dir=WORK) as tmp:
        path = Path(tmp)
        runtime = compile_native(path)
        command('podman', 'build', '--pull=never', '--network=none', '--http-proxy=false', '--quiet',
                '-f', RECIPE, '--build-arg', 'BASE=' + BASE['image'], '--build-arg', 'BUILDER=' + BUILD['builder'],
                '--build-arg', 'VERSION=' + BUILD['version'],
                '--iidfile', path / 'image.iid', '--tag', tag, runtime)
        (path / 'image.iid').replace(receipt)
    verified_image()
    return True
