import json
import secrets
import signal
import sys

from setup_lab import LOCK, command, exists, image, preflight


def require_owner(identity, run):
    if identity.get('Name') != 'sre-' + run or identity.get('Labels', {}).get('labs.local/run') != run:
        raise RuntimeError('foreign pod ownership; refusing mutation')


def verify_owner_guard(run):
    try:
        require_owner({'Name':'sre-' + run, 'Labels':{'labs.local/run':'foreign'}}, run)
    except RuntimeError:
        return
    raise AssertionError('foreign owner accepted')


def pod_exists(name):
    return command('podman', 'pod', 'exists', name, ok=(0, 1)) == 0


def inspect(name, run):
    identity = json.loads(command('podman', 'pod', 'inspect', name, capture=True))
    if isinstance(identity, list):
        identity, = identity
    require_owner(identity, run)
    return identity['Id']


def lifecycle(body, cleanup):
    failure = None
    try:
        body()
    except BaseException as exc:
        failure = exc
        raise
    finally:
        try:
            cleanup()
        except BaseException as exc:
            if failure is None:
                raise
            print(f'cleanup failure: {exc}', file=sys.stderr)


def pod(row, ref, run, action, emulator_image, interrupt=False):
    name, runner = 'sre-' + run, 'runner-' + run
    if pod_exists(name):
        raise RuntimeError('pod name already in use')
    owned, started = None, False
    provider, = row['providers']
    emulator = LOCK['emulators'][provider]
    common = ['--detach', '--pull=never', '--http-proxy=false', '--security-opt=no-new-privileges',
              '--cap-drop=all', '--pod', name, '--label', 'labs.local/run=' + run]

    def phase(value):
        if inspect(name, run) != owned:
            raise RuntimeError('pod identity changed')
        command('podman', 'exec', runner, '/opt/lab/run', value, timeout=420)

    def run_pod():
        nonlocal owned, started
        command('podman', 'pod', 'create', '--network', 'none', '--name', name, '--label', 'labs.local/run=' + run, capture=True)
        owned = inspect(name, run)
        flags = [arg for k, v in emulator['env'].items() for arg in ('--env', f'{k}={v}')]
        # The image's root entrypoint uses chroot to drop privileges. Start unprivileged instead.
        command('podman', 'run', *common, '--name', provider + '-' + run, *flags,
                '--user=1001:1001', '--entrypoint=/app/application', emulator_image,
                '-Dquarkus.http.host=127.0.0.1', capture=True)
        env = {'LAB_ID':row['id'], 'LAB_PROVIDERS':provider, 'LAB_RUN':run, 'LAB_ACTION':action, 'LAB_RUNTIME':'pod'}
        command('podman', 'run', *common, '--name', runner,
                *(x for k, v in env.items() for x in ('--env', f'{k}={v}')), ref, 'serve', capture=True)
        started = True
        phase('provision')
        if interrupt:
            raise InterruptedError('requested interruption after provisioning')
        phase('healthy')
        phase('incident')

    def remove():
        if not pod_exists(name):
            if owned:
                raise RuntimeError(f'{name}: disappeared before cleanup')
            return
        current = inspect(name, run)
        if owned and current != owned:
            raise RuntimeError('pod identity changed before cleanup')
        def remove_pod():
            if inspect(name, run) != current:
                raise RuntimeError('pod identity changed')
            command('podman', 'pod', 'rm', '--force', current, capture=True)
            if pod_exists(name) or command('podman', 'ps', '-aq', '--filter', 'label=labs.local/run=' + run, capture=True):
                raise RuntimeError(f'{name}: owned containers remain')
            print('pod removed; no owned containers remain', flush=True)
        lifecycle(lambda: phase('cleanup') if started else None, remove_pod)

    lifecycle(run_pod, remove)


def execute(row, tree, action, *, interrupt=False):
    preflight(row['id'])
    ref = image(row, tree)
    images = {p: LOCK['emulators'][p]['image'] for p in row['providers']}
    if 'gcp' in images:
        from floci_gcp import verified_image
        images['gcp'] = verified_image()
    if not exists(ref) or not all(exists(source) for source in images.values()):
        raise RuntimeError(f"missing prepared image; run ./lab prepare {row['id']}")
    run = secrets.token_hex(8)
    verify_owner_guard(run)
    def stop(signum, frame):
        raise InterruptedError(f'interrupted by signal {signum}')
    for signum in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, stop)
    if row['runtime'] == 'kind':
        from cluster import cluster
        cluster(row, ref, run, action, images, interrupt)
    else:
        pod(row, ref, run, action, images[row['providers'][0]], interrupt)
