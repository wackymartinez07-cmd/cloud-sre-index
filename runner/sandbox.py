"""Runtime plumbing only. All projects run in a disposable, private network."""
import base64
import http.client
import http.server
import json
import os
from pathlib import Path
import re
import socket
import threading
import time
from urllib.parse import urlsplit

WORK = Path('/work')
AWS = 'http://127.0.0.1:4566'
GCP = 'http://127.0.0.1:4588'
AZURE = 'http://127.0.0.1:4577'
PROJECT = 'sre-local'
GATES = {'aws': 'http://127.0.0.1:9101', 'azure': 'http://127.0.0.1:9102', 'gcp': 'http://127.0.0.1:9103'}
ORIGINS = {AWS, GCP, AZURE, *GATES.values(), *(f'http://127.0.0.1:{p}' for p in (8080, 8101, 8102, 8103, 8199, 8200))}


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def local(url):
    u = urlsplit(url)
    if f'{u.scheme}://{u.netloc}' not in ORIGINS or u.fragment or '\\' in url or any(ord(c) < 32 for c in url):
        raise ValueError('refused nonlocal or malformed endpoint')
    return u


def reject_redirect(status):
    if 300 <= status < 400:
        raise ValueError('refused HTTP redirect')


def request(method, url, body=None, headers=None, timeout=5):
    u = local(url)
    headers = dict(headers or {})
    if isinstance(body, (dict, list)):
        body = json.dumps(body, separators=(',', ':'), sort_keys=True).encode()
        headers.setdefault('Content-Type', 'application/json')
    if u.port in (4588, 9103, 4577):
        headers.setdefault('Authorization', 'Bearer local-test')
    conn = http.client.HTTPConnection('127.0.0.1', u.port, timeout=timeout)
    try:
        conn.request(method, (u.path or '/') + ('?' + u.query if u.query else ''), body=body, headers=headers)
        resp = conn.getresponse()
        reject_redirect(resp.status)
        return resp.status, resp.read(), {k.lower(): v for k, v in resp.getheaders()}
    finally:
        conn.close()


def api(method, url, body=None, *, ok=(200, 201, 202, 204), headers=None):
    status, raw, _ = request(method, url, body, headers)
    check(status in ok, f'{method} {urlsplit(url).path}: HTTP {status}, expected {ok}')
    return json.loads(raw) if raw else {}


def poll(read, accept=bool, *, timeout=15, interval=0.15):
    end = time.monotonic() + timeout
    while True:
        value = read()
        if accept(value):
            return value
        if time.monotonic() >= end:
            raise TimeoutError('bounded observation did not converge')
        time.sleep(interval)


def output(name):
    return json.loads((WORK / 'outputs.json').read_text())[name]['value']


def aws(service, endpoint=AWS):
    import boto3
    from botocore.config import Config
    check(endpoint in (AWS, GATES['aws']), 'invalid AWS origin')
    client = boto3.session.Session().client(
        service, region_name='us-east-1', endpoint_url=endpoint,
        aws_access_key_id='test', aws_secret_access_key='test',
        config=Config(retries={'total_max_attempts': 1}, s3={'addressing_style': 'path'},
                      proxies={}, connect_timeout=2, read_timeout=6,
                      request_checksum_calculation='when_required', response_checksum_validation='when_required'))

    def before(request, **kwargs):
        local(request.url)
        check(request.url.startswith(endpoint + '/'), 'unexpected AWS endpoint')

    def after(response=None, **kwargs):
        if response:
            reject_redirect(response[0].status_code)

    client.meta.events.register('before-send', before)
    client.meta.events.register_first('needs-retry', after)
    return client


def storage(kind, endpoint=AZURE):
    from azure.core.credentials import AzureNamedKeyCredential
    from azure.core.pipeline.transport import RequestsTransport
    from azure.storage.blob import BlobServiceClient
    from azure.storage.queue import QueueServiceClient
    from azure.data.tables import TableServiceClient
    check(endpoint in (AZURE, GATES['azure']), 'invalid Azure origin')
    account = output('account')
    check(re.fullmatch('[a-z0-9]{3,24}', account), 'invalid account name')
    check((WORK / 'arm-verified').read_text() == account, 'account not verified through ARM')
    url = endpoint + '/' + account + ('' if kind == 'blob' else '-' + kind)

    class PrivateTransport(RequestsTransport):
        def send(self, request, **kwargs):
            local(request.url)
            check(request.url.startswith(url + '/') or request.url.split('?')[0] == url, 'unexpected Azure endpoint')
            result = super().send(request, **kwargs)
            reject_redirect(result.status_code)
            return result

    credential = AzureNamedKeyCredential(account, base64.b64encode(b'local-test-only').decode())
    options = dict(credential=credential, retry_total=0, connection_timeout=2, read_timeout=6,
                   transport=PrivateTransport(use_env_settings=False))
    if kind == 'table':
        return TableServiceClient(endpoint=url, **options)
    return {'blob': BlobServiceClient, 'queue': QueueServiceClient}[kind](account_url=url, **options)


def repair(address):
    from lifecycle import plan, apply, stable
    plan('repair', {address}, ['update'])
    apply('repair')
    stable()


def event(phase, outcome, started, **details):
    row = dict(project=os.environ['LAB_ID'], scenario=os.environ['LAB_PHASE'], phase=phase,
               outcome=outcome, elapsed_ms=round((time.monotonic() - started) * 1000, 3), **details)
    with (WORK / 'events.jsonl').open('a') as f:
        f.write(json.dumps(row, sort_keys=True) + '\n')
    print(json.dumps(row, sort_keys=True), flush=True)


def metrics(values):
    for name, value in values.items():
        check(re.fullmatch(r'[a-z][a-z0-9_]*(?:\{window="(?:5m|60m)"\})?', name), 'invalid metric or unbounded label')
        check(type(value) in (int, float), 'non-numeric metric')
    tmp = WORK / 'metrics.tmp'
    tmp.write_text(''.join(f'{k} {v}\n' for k, v in sorted(values.items())))
    tmp.replace(WORK / 'metrics')
    check(request('GET', 'http://127.0.0.1:8080/healthz')[0] == 200, 'healthz failed')
    check(request('GET', 'http://127.0.0.1:8080/metrics')[1] == (WORK / 'metrics').read_bytes(), 'metrics mismatch')


def guard_tests():
    external = 'https://example.invalid'
    address = ('127.0.0.1', 8199)

    class Redirect(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response_only(302)
            self.send_header('Location', external)
            self.end_headers()

    connect = socket.socket.connect
    resolve = socket.getaddrinfo
    def guarded(sock, target):
        check(target == address, 'attempted a connection outside the redirect test')
        return connect(sock, target)
    def loopback(host, port, *args, **kwargs):
        check((host, port) == address, 'attempted resolution before origin validation')
        return resolve(host, port, *args, **kwargs)

    with http.server.HTTPServer(address, Redirect) as server:
        server.timeout = 3
        thread = threading.Thread(target=server.handle_request)
        thread.start()
        socket.socket.connect, socket.getaddrinfo = guarded, loopback
        try:
            for url in (external, AWS + '@example.invalid/', 'http://127.0.0.1:8199'):
                try:
                    request('GET', url)
                except ValueError as exc:
                    check('redirect' in str(exc) if url.endswith(':8199') else 'nonlocal' in str(exc),
                          'wrong rejection reason')
                    continue
                raise AssertionError('origin or redirect accepted')
        finally:
            socket.socket.connect, socket.getaddrinfo = connect, resolve
            thread.join()
