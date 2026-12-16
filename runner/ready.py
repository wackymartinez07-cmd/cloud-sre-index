"""Kubelet executes this inside the runner, in the sidecars' network namespace."""
import os
from pathlib import Path

from sandbox import AZURE, GCP, api, aws, check, request

check(Path('/drill/runId').read_text().strip() == os.environ['LAB_RUN'], 'mount belongs to another run')
check(request('GET', 'http://127.0.0.1:8080/healthz', timeout=1)[:2] == (200, b'ok\n'), 'runner unavailable')
for provider in os.environ['LAB_PROVIDERS'].split(','):
    if provider == 'aws':
        check(aws('sts').get_caller_identity()['Account'], 'STS unavailable')
    elif provider == 'gcp':
        api('GET', GCP + '/storage/v1/b?project=sre-local')
    elif provider == 'azure':
        api('GET', AZURE + '/subscriptions/00000000-0000-0000-0000-000000000001/resourcegroups?api-version=2021-04-01')
    else:
        raise ValueError('unrecognized sidecar')
