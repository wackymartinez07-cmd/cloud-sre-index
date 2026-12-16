import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from urllib.parse import quote, urlsplit

from sandbox import AWS, GCP, AZURE, WORK, PROJECT, api, aws, check, output, poll, request

INFRA = WORK / 'infra'
ROOT = Path('/opt/project')
PROVIDERS = os.environ['LAB_PROVIDERS'].split(',')
RUN = os.environ['LAB_RUN']
OWNED = set(json.loads((ROOT / 'infra/owned.json').read_text()))


def tofu(*args, codes=(0,)):
    result = subprocess.run(['tofu', *args], cwd=INFRA, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, timeout=180)
    if result.returncode not in codes:
        # Never echo plans, state or provider diagnostics containing credentials.
        summary = next((line.strip() for line in result.stderr.splitlines() if 'Error:' in line), 'operation failed')
        raise RuntimeError(f'tofu {args[0]} exit {result.returncode}: {summary[:180]}')
    return result


def inspect_plan(doc, expected, actions):
    check(doc.get('variables', {}).get('run_id', {}).get('value') == RUN, 'foreign run in plan')
    check(expected <= OWNED, 'foreign resource requested')
    changes = {r['address']: r['change'] for r in doc.get('resource_changes', [])
               if r['change']['actions'] != ['no-op']}
    check(set(changes) == expected and all(change['actions'] == actions for change in changes.values()),
          f'unsafe plan: {sorted(changes)}; expected {actions} on {sorted(expected)}')
    config = doc['configuration']['provider_config']
    targets = {'aws': AWS, 'google': GCP, 'azurerm': 'localhost:4577'}
    for provider in config.values():
        name = provider['name']
        check(name in targets and provider['full_name'] == 'registry.opentofu.org/hashicorp/' + name, 'unexpected provider')
        expr = provider['expressions']
        if name == 'azurerm':
            check(expr['metadata_host']['constant_value'] == targets[name] and expr['use_cli']['constant_value'] is False,
                  'Azure discovery escaped sandbox')
        if name == 'google':
            check(expr['universe_domain']['constant_value'] == 'localhost', 'public Google discovery enabled')
            endpoints = [v['constant_value'] for k, v in expr.items() if k.endswith('_custom_endpoint')]
            check(len(endpoints) >= 7 and all(e.startswith(GCP + '/') for e in endpoints), 'nonlocal Google endpoint')
    for addr, change in changes.items():
        values = change['before'] if actions == ['delete'] else change['after']
        if addr.startswith('azurerm_private_dns_zone.'):
            check(values['name'] == 'svc.internal' and RUN in values['resource_group_name'], 'foreign private zone')
        else:
            check(RUN in json.dumps(values), f'ownership missing: {addr}')


def plan(label, expected, actions):
    args = ['plan', '-input=false', '-no-color', '-detailed-exitcode', '-out=' + label + '.plan']
    if label == 'remove':
        args.append('-destroy')
    result = tofu(*args, codes=(0, 2))
    check(result.returncode == 2, f'{label} plan missing expected changes')
    inspect_plan(json.loads(tofu('show', '-json', label + '.plan').stdout), expected, actions)
    print(f'{label}: plan exit 2; reviewed {", ".join(sorted(expected))}', flush=True)


def apply(label):
    tofu('apply', '-no-color', '-input=false', label + '.plan')


def stable():
    tofu('plan', '-no-color', '-input=false', '-detailed-exitcode')
    print('steady state: plan exit 0', flush=True)


def preflight():
    pending = (OSError, AssertionError)
    if 'aws' in PROVIDERS:
        from botocore.exceptions import EndpointConnectionError
        pending += (EndpointConnectionError,)
        sts = aws('sts')

    def probe():
        try:
            if 'aws' in PROVIDERS:
                sts.get_caller_identity()
            if 'gcp' in PROVIDERS:
                api('GET', GCP + '/storage/v1/b?project=' + PROJECT)
            if 'azure' in PROVIDERS:
                status, pem, _ = request('GET', AZURE + '/_floci/tls-cert')
                if status != 200 or not pem.startswith(b'-----BEGIN CERTIFICATE-----'):
                    return False
                (WORK / 'floci.crt').write_bytes(pem)
                api('GET', AZURE + '/subscriptions/00000000-0000-0000-0000-000000000001/resourcegroups?api-version=2021-04-01')
            return True
        except pending:
            return False
    poll(probe, timeout=60, interval=0.5)


def arm_child():
    values = json.loads((WORK / 'outputs.json').read_text())
    if 'account' in values:
        kind, version, name = 'Microsoft.Storage/storageAccounts', '2023-01-01', output('account')
    elif 'vault' in values:
        kind, version, name = 'Microsoft.KeyVault/vaults', '2023-07-01', output('vault')
    else:
        return None
    group = output('group_id')
    check(RUN in group and RUN in name and re.fullmatch('[a-z0-9]{3,24}', name), 'foreign ARM resource')
    return f'{AZURE}{group}/providers/{kind}/{name}?api-version={version}', name


def arm_check(remove=False):
    child = arm_child()
    if not child:
        return
    url, name = child
    if remove:
        if request('GET', url)[0] == 200:
            status = request('DELETE', url)[0]
            check(status in (200, 202, 204), f'ARM child removal: HTTP {status}')
        poll(lambda: request('GET', url)[0] == 404)
    else:
        resource = api('GET', url)
        check(resource['name'] == name and resource['id'].lower() == urlsplit(url).path.lower(), 'ARM child not provisioned')
        (WORK / 'arm-verified').write_text(name)


def aws_present(kind, values):
    from botocore.exceptions import ClientError
    v = values
    try:
        if kind == 'vpc':
            return bool(aws('ec2').describe_vpcs(VpcIds=[v['id']])['Vpcs'])
        if kind == 'security_group':
            return bool(aws('ec2').describe_security_groups(GroupIds=[v['id']])['SecurityGroups'])
        if kind == 'secretsmanager_secret':
            secret = aws('secretsmanager').describe_secret(SecretId=v['arn'])
            if 'DeletedDate' in secret:
                print('Secret scheduled for deletion; residual state ends with emulator')
                return False
            return True
        if kind == 'kinesis_stream':
            return bool(aws('kinesis').describe_stream(StreamName=v['name'])['StreamDescription'])
        if kind == 'iam_role':
            return bool(aws('iam').get_role(RoleName=v['name'])['Role'])
        if kind == 'sfn_state_machine':
            return bool(aws('stepfunctions').describe_state_machine(stateMachineArn=v['arn']))
        if kind == 'cloudwatch_log_group':
            return any(g['logGroupName'] == v['name'] for g in aws('logs').describe_log_groups(logGroupNamePrefix=v['name'])['logGroups'])
        if kind == 'route53_zone':
            return bool(aws('route53').get_hosted_zone(Id=v['zone_id'])['HostedZone'])
        if kind == 'dynamodb_table':
            return bool(aws('dynamodb').describe_table(TableName=v['name'])['Table'])
        if kind == 's3_bucket':
            aws('s3').head_bucket(Bucket=v['bucket'])
            return True
        raise AssertionError(f'unhandled AWS resource: {kind}')
    except ClientError as exc:
        if exc.response['Error']['Code'] in ('404', 'NoSuchBucket', 'NoSuchHostedZone', 'NoSuchEntity',
                'ResourceNotFoundException', 'InvalidVpcID.NotFound', 'InvalidGroup.NotFound', 'StateMachineDoesNotExist'):
            return False
        raise


def present(r):
    k, v = r['type'], r['values']
    if k.startswith('aws_'):
        return aws_present(k[4:], v)
    if k.startswith('azurerm_'):
        ver = {'azurerm_resource_group': '2021-04-01', 'azurerm_resource_group_template_deployment': '2022-09-01',
               'azurerm_private_dns_zone': '2020-06-01'}[k]
        url = AZURE + v['id'] + '?api-version=' + ver
    elif k == 'google_storage_bucket':
        url = GCP + '/storage/v1/b/' + quote(v['name'], safe='')
    elif k == 'google_logging_metric':
        url = GCP + '/v2/projects/sre-local/metrics/' + quote(v['name'], safe='')
    elif k.startswith('google_monitoring_'):
        url = GCP + '/v3/' + v['name']
    else:
        url = GCP + '/v1/' + v['id']
    status = request('GET', url)[0]
    check(status in (200, 404), f'{k} read-back HTTP {status}')
    return status == 200


def resources():
    state = json.loads(tofu('show', '-json').stdout)
    return state.get('values', {}).get('root_module', {}).get('resources', [])


def provision():
    preflight()
    shutil.copytree(ROOT / 'infra', INFRA)
    # Only a local provider file and a declarative project root enter the runner.
    text = (INFRA / 'provider.tf').read_text()
    if 'aws' in PROVIDERS:
        endpoints = text.split('endpoints {', 1)[1].split('}', 1)[0]
        check(set(re.findall(r'"([^"]+)"', endpoints)) == {AWS}, 'nonlocal AWS endpoints')
    tofu('init', '-no-color', '-input=false', '-plugin-dir=/mirror', '-lockfile=readonly')
    tofu('validate', '-no-color')
    plan('create', OWNED, ['create'])
    apply('create')
    (WORK / 'outputs.json').write_text(tofu('output', '-json').stdout)
    rows = resources()
    check({r['address'] for r in rows} == OWNED, 'unexpected resource state')
    for r in rows:
        poll(lambda: present(r))
    arm_check()
    stable()


def cleanup():
    state = INFRA / 'terraform.tfstate'
    if not state.exists() or state.stat().st_size == 0:
        print('no local state to destroy')
        return
    errors = []
    rows = resources()
    if (WORK / 'outputs.json').exists():
        try:
            from src.drill import cleanup as release
            release()
        except Exception as exc:
            errors.append(f'application cleanup: {type(exc).__name__}: {exc}')
        try:
            arm_check(remove=True)
        except Exception as exc:
            errors.append(f'ARM cleanup: {exc}')
    if rows:
        plan('remove', {r['address'] for r in rows}, ['delete'])
        apply('remove')
    check(not tofu('state', 'list').stdout.strip(), 'nonempty state after destroy')
    for r in rows:
        if r['type'].startswith('google_kms_'):
            print('KMS identities are not deletable; residual state ends with emulator')
        else:
            poll(lambda: not present(r))
    if (WORK / 'outputs.json').exists() and (child := arm_child()):
        check(request('GET', child[0])[0] == 404, 'orphaned ARM child')
        if 'KeyVault' in child[0]:
            print('Vault soft-delete state, if retained, ends with emulator')
    check(not errors, '; '.join(errors))
    print('cleanup: empty state and remote absence checked', flush=True)
