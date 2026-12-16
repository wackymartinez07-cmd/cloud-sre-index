"""One ephemeral kind control plane. No operations on a caller's kubeconfig."""
import ipaddress
import json
import os
from pathlib import Path
import re
from string import Template
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit

from catalog import CACHE, ROOT
from execute import lifecycle
from setup_lab import LOCK, ansible, command, environment, preflight, sha

NS = 'sre-workload'
CONTROL = 'sre-control'
FUNCTION = 'function-patch-and-transform'
XR = 'sresandbox.labs.local/exercise'
LABEL = 'io.x-k8s.kind.cluster'


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def delegated():
    path = next(line.split('::', 1)[1] for line in Path('/proc/self/cgroup').read_text().splitlines() if line.startswith('0::'))
    cgroup = Path('/sys/fs/cgroup') / path.lstrip('/')
    return os.access(cgroup / 'cgroup.subtree_control', os.W_OK) and {'cpu','memory','pids'} <= set((cgroup / 'cgroup.controllers').read_text().split())


def observe(read, predicate, reason, timeout=180):
    end = time.monotonic() + timeout
    while True:
        value = read()
        if predicate(value):
            return value
        if time.monotonic() >= end:
            raise RuntimeError('timed out: ' + reason)
        time.sleep(2)


class Session:
    def __init__(self, directory):
        self.dir = Path(directory)
        require(self.dir.parent == CACHE and self.dir.resolve() == self.dir and self.dir.stat().st_uid == os.getuid(), 'unsafe run directory')
        options = json.loads((self.dir / 'request.json').read_text())
        self.run = options['run']
        require(re.fullmatch('[a-f0-9]{16}', self.run), 'invalid cluster identity')
        self.name = 'sre-' + self.run
        self.ref = options['runner']
        self.images = options['images']
        self.tags = {p: 'localhost/sre-' + p + ':' + source.split('sha256:')[1][:32]
                     for p, source in self.images.items()}
        self.cfg = self.dir / 'kubeconfig'
        self.identity = self.dir / 'identity.json'
        self.env = environment()
        self.env.update(KIND_EXPERIMENTAL_PROVIDER='podman', KUBECONFIG=str(self.cfg),
                        HELM_CACHE_HOME=str(self.dir/'helm-cache'), HELM_CONFIG_HOME=str(self.dir/'helm-config'),
                        HELM_DATA_HOME=str(self.dir/'helm-data'), XDG_CACHE_HOME=str(self.dir/'cache'))
        self.bound = None

    def call(self, *args, **kwargs):
        return command(*args, env=self.env, **kwargs)

    def nodes(self):
        return self.call('podman','ps','-aq','--no-trunc','--filter',f'label={LABEL}={self.name}',capture=True).splitlines()

    def fresh(self):
        require(not self.nodes() and not self.cfg.exists() and not self.identity.exists(), 'refusing existing cluster name or configuration')
        require(self.call('podman','container','exists',self.name + '-control-plane',ok=(0,1)) == 1, 'node name already in use')

    def identify(self):
        nodes = self.nodes()
        require(len(nodes) == 1, f'{self.name}: expected one owned node')
        node = nodes[0]
        meta = json.loads(self.call('podman', 'inspect', node, capture=True))[0]
        require(meta['Name'].lstrip('/') == self.name + '-control-plane' and meta['Config']['Labels'][LABEL] == self.name,
                'foreign node; refusing cluster operation')
        require(self.cfg.is_file() and not self.cfg.is_symlink(), 'no private kubeconfig; cannot verify ownership')
        view = json.loads(self.call(CACHE/'kubectl','--kubeconfig',self.cfg,'config','view','--minify','-o','json',capture=True))
        context = 'kind-' + self.name
        cluster, = view['clusters']
        server = urlsplit(cluster['cluster']['server'])
        require(view['current-context'] == context and cluster['name'] == context and server.scheme == 'https'
                and server.hostname == '127.0.0.1' and server.port and not server.username, 'unexpected context or API address')
        forwarded = self.call('podman','port',node,'6443/tcp',capture=True)
        require(forwarded == '127.0.0.1:' + str(server.port), 'kubeconfig does not address the owned node')
        record = {'node':node,'config':sha(self.cfg),'name':self.name}
        if self.identity.exists():
            require(json.loads(self.identity.read_text()) == record, 'cluster identity changed')
        else:
            self.identity.write_text(json.dumps(record))
        self.bound = record

    def k(self, *args, namespace=None, data=None, echo=False, rejection=False, timeout=240):
        require(self.bound and self.cfg.is_file() and not self.cfg.is_symlink() and sha(self.cfg) == self.bound['config'], 'unverified cluster config')
        cmd = [CACHE/'kubectl','--kubeconfig',self.cfg,'--context','kind-'+self.name,'--cache-dir',self.dir/'discovery']
        if namespace:
            cmd += ['-n',namespace]
        result = subprocess.run([*cmd,*args], input=data, env=self.env, timeout=timeout, text=True,
                                stdout=None if echo else subprocess.PIPE, stderr=subprocess.PIPE)
        if rejection:
            require(result.returncode != 0 and 'phase rejected by mounted scenario' in result.stderr, 'unselected phase was not explicitly rejected')
        elif result.returncode:
            raise RuntimeError(f'kubectl {args[0]} failed: {result.stderr.strip()[-650:]}')
        return (result.stdout or '').strip()

    def apply(self, resource):
        data = json.dumps(resource) if isinstance(resource, dict) else resource
        self.k('apply','-f','-',data=data)

    def get(self, resource, namespace=NS):
        text = self.k('get',resource,'-o','json','--ignore-not-found',namespace=namespace)
        return json.loads(text) if text else None

    def wait(self, resource, *conditions, namespace=None, seconds=180):
        self.k('wait', resource, *('--for=condition=' + c + '=True' for c in conditions),
               f'--timeout={seconds}s',namespace=namespace,timeout=seconds+15)

    def load(self, source, tag):
        image_id = self.call('podman','image','inspect',source,'--format','{{.Id}}',capture=True).removeprefix('sha256:')
        archive = self.dir / 'image.tar'
        try:
            self.call('podman','save','--format=docker-archive','-o',archive,source,*([tag] if tag != source else []))
            self.call(CACHE/'kind','load','image-archive',archive,'--name',self.name)
            actual = json.loads(self.call('podman','exec',self.bound['node'],'crictl','inspecti','-o','json',tag,capture=True))['status']
            require(image_id == actual['id'].removeprefix('sha256:') and tag in actual['repoTags'], f'{tag}: imported image identity mismatch')
        finally:
            archive.unlink(missing_ok=True)

    def isolate(self):
        self.k('apply','-f',ROOT/'platform/isolation.yaml')
        self.load(self.ref,self.ref)
        for namespace, name, addr in [(CONTROL,'peer','0.0.0.0'),(CONTROL,'client','127.0.0.1'),(NS,'client','127.0.0.1')]:
            self.apply({'apiVersion':'v1','kind':'Pod','metadata':{'name':name,'namespace':namespace},'spec':{
                'automountServiceAccountToken':False,'enableServiceLinks':False,'restartPolicy':'Never','terminationGracePeriodSeconds':1,
                'containers':[{'name':'probe','image':self.ref,'imagePullPolicy':'Never',
                    'command':['python','-m','http.server','8091','--bind',addr,'--directory','/tmp'],
                    'resources':{'requests':{'cpu':'10m','memory':'32Mi'},'limits':{'cpu':'200m','memory':'96Mi'}},
                    'securityContext':{'allowPrivilegeEscalation':False,'runAsNonRoot':True,'capabilities':{'drop':['ALL']}},
                    'readinessProbe':{'exec':{'command':['python','-c',"import socket; socket.create_connection(('127.0.0.1',8091),1).close()"]},'periodSeconds':2}}
                ]}})
        for namespace in (CONTROL,NS):
            self.k('wait','pod','--all','--for=condition=Ready','--timeout=100s',namespace=namespace)
        ip = str(ipaddress.ip_address(self.get('pod/peer',CONTROL)['status']['podIP']))
        probe = '''import errno, http.client, sys
conn = http.client.HTTPConnection(sys.argv[1],8091,timeout=3)
try:
    conn.request('GET','/')
    print(conn.getresponse().status)
except OSError as e:
    if not isinstance(e,TimeoutError) and e.errno not in (errno.EPERM,errno.EACCES,errno.EHOSTUNREACH,errno.ENETUNREACH,errno.ECONNREFUSED): raise
    print('blocked')'''
        def reach(namespace, host):
            return self.k('exec','pod/client','-c','probe','--','python','-c',probe,host,namespace=namespace)
        require(reach(CONTROL,ip) == '200', 'positive network control failed')
        require(reach(NS,'127.0.0.1') == '200', 'sandbox loopback blocked')
        require(reach(NS,ip) == 'blocked' and reach(CONTROL,ip) == '200', 'network policy not enforced; refusing emulation')
        print('control peer reachable; sandbox loopback reachable; peer egress denied')
        self.k('delete','pod/client','--wait=true','--timeout=45s',namespace=NS)
        self.k('delete','pod/client','pod/peer','--wait=true','--timeout=45s',namespace=CONTROL)

    def service_routing(self):
        ns = 'kube-system'
        proxy = 'daemonset/kube-proxy'
        observe(lambda:self.get(proxy,ns),lambda obj:obj and obj['status'].get('currentNumberScheduled'), 'kube-proxy scheduling',60)
        def status():
            ds = self.get(proxy,ns)
            pods = json.loads(self.k('get','pods','-l','k8s-app=kube-proxy','-o','json',namespace=ns))['items']
            if any(c.get('restartCount') or c['state'].get('terminated') for p in pods for c in p['status'].get('containerStatuses',[])):
                return 'crash'
            if ds['status'].get('numberReady') == 1 and self.get('deployment/coredns',ns)['status'].get('readyReplicas'):
                return 'ready'
            return None
        if observe(status,bool,'kube-proxy startup',90) == 'crash':
            logs = self.k('logs',proxy,'--tail=20',namespace=ns)
            require('fsnotify watcher init: too many open files' in logs, 'kube-proxy failed: ' + logs[-260:])
            # Only in this fresh cluster. Avoid the config file watcher without
            # touching any host limit or changing kind's rootless conntrack settings.
            import yaml
            cfg = yaml.safe_load(self.get('configmap/kube-proxy',ns)['data']['config.conf'])
            require(cfg['mode']=='iptables' and cfg['conntrack']['maxPerCore']==0, 'unexpected proxy configuration')
            container = self.get(proxy,ns)['spec']['template']['spec']['containers'][0]
            old = container['command']
            args = [a for a in old if not a.startswith('--config=')]
            require(len(args)==len(old)-1, 'unexpected kube-proxy command')
            args.extend(['--proxy-mode=iptables','--cluster-cidr='+cfg['clusterCIDR'],
                         '--kubeconfig='+cfg['clientConnection']['kubeconfig'],'--conntrack-max-per-core=0',
                         '--conntrack-tcp-timeout-established=0s','--conntrack-tcp-timeout-close-wait=0s'])
            target = '/spec/template/spec/containers/0/command'
            # The replacement doesn't need access to host device nodes.
            security = {'privileged':False,'allowPrivilegeEscalation':False,
                        'capabilities':{'add':['NET_ADMIN','NET_RAW']}}
            patch = [{'op':'test','path':target,'value':old},{'op':'replace','path':target,'value':args},
                     {'op':'add','path':'/spec/template/spec/containers/0/securityContext','value':security}]
            self.k('patch',proxy,'--type=json','-p',json.dumps(patch),namespace=ns)
            print('used equivalent kube-proxy flags instead of a file watcher in the disposable cluster')
        self.k('rollout','status',proxy,'--timeout=90s',namespace=ns)
        self.k('rollout','status','deployment/coredns','--timeout=90s',namespace=ns)

    def bootstrap(self):
        self.identify()
        self.service_routing()
        self.isolate()
        for p, source in self.images.items():
            self.load(source, self.tags[p])
        values = self.dir / 'values.json'
        # These clusters use XRDs and Functions only, not Providers or Usage
        # resources. Don't start the optional Usage webhook's certificate watcher.
        # The Function still uses mTLS; the workload has no service account token.
        values.write_text(json.dumps({'image':{'ignoreTag':True,'repository':LOCK['crossplane']},
                                      'webhooks':{'enabled':False},'usages':{'enabled':False}}))
        self.call(CACHE/'helm','install','crossplane',CACHE/'crossplane-2.5.0.tgz','--kubeconfig',self.cfg,
                  '--namespace','crossplane-system','--create-namespace','--wait','--timeout','5m','-f',values,timeout=330)
        self.apply({'apiVersion':'pkg.crossplane.io/v1','kind':'Function','metadata':{'name':FUNCTION},'spec':{'package':LOCK['function']}})
        def function_ready():
            func = self.get('function.pkg.crossplane.io/'+FUNCTION, None)
            conditions = {c['type']:c['status'] for c in func.get('status',{}).get('conditions',[])}
            if all(conditions.get(k)=='True' for k in ('Installed','Healthy')):
                return True
            pods = json.loads(self.k('get','pods','-o','json',namespace='crossplane-system'))['items']
            for pod in pods:
                for c in pod['status'].get('containerStatuses',[]):
                    if c.get('restartCount',0) >= 2 and not c.get('ready'):
                        last = self.k('logs',pod['metadata']['name'],'-c',c['name'],'--previous','--tail=8',namespace='crossplane-system')
                        raise RuntimeError(f"controller {c['name']} restarted: {last[-700:]}")
            return False
        observe(function_ready,bool,'function Installed and Healthy')
        self.k('apply','-f',ROOT/'platform/rbac.yaml')
        self.k('apply','-f',ROOT/'platform/xrd.yaml')
        self.wait('xrd/sresandboxes.labs.local','Established')
        print('verified imported images, Crossplane function and namespaced XRD')

    def sandbox(self, tree, action, interrupt):
        self.identify()
        def manifest(name):
            p = tree / 'platform' / name
            require(p.resolve() == p, 'unsafe platform input')
            return Template(p.read_text()).substitute(run_id=self.run, runner_image=self.ref, action=action,
                                                       **{p + '_image': tag for p, tag in self.tags.items()})
        def ready():
            try:
                self.wait(XR,'Synced','Ready',namespace=NS)
                self.k('wait','pod','-l','app=sandbox','--for=condition=Ready','--timeout=180s',namespace=NS)
            except RuntimeError:
                try:
                    for c in (self.get(XR) or {}).get('status',{}).get('conditions',[]):
                        print(c['type'],c['status'],c.get('message','')[:480],file=sys.stderr)
                    print(self.k('get','pods',namespace=NS),file=sys.stderr)
                    events = json.loads(self.k('get','events','--field-selector=type=Warning','-o','json',namespace=NS))
                    for e in events['items'][-5:]:
                        print(e['reason'],e.get('message','')[:380],file=sys.stderr)
                except RuntimeError as diagnostic:
                    print('diagnostics:',diagnostic,file=sys.stderr)
                raise
        def mounted(phase):
            def matches():
                data = (self.get('configmap/drill') or {}).get('data',{})
                if data != {'runId':self.run,'scenario':phase}:
                    return False
                return self.k('exec','deploy/sandbox','-c','runner','--','python','-c',
                              "from pathlib import Path; print(Path('/drill/runId').read_text(),Path('/drill/scenario').read_text())",
                              namespace=NS) == self.run+' '+phase
            observe(matches, bool, 'mounted scenario ' + phase)
        def phase(name, reject=False):
            self.k('exec','deploy/sandbox','-c','runner','--','/opt/lab/run',name,namespace=NS,echo=not reject,rejection=reject,timeout=420)
        def owned(obj):
            return obj and any(r['uid']==uid and r.get('controller') for r in obj['metadata'].get('ownerReferences',[]))
        if action == 'verify':
            # A different generated identity must fail before kubectl can run.
            actual = self.bound
            self.bound = {**actual, 'config':'foreign'}
            try:
                self.k('get','namespace',NS)
            except RuntimeError as exc:
                require(str(exc) == 'unverified cluster config', 'foreign config reached kubectl')
            else:
                raise AssertionError('foreign config accepted')
            finally:
                self.bound = actual
        self.apply(manifest('composition.yaml'))
        self.apply(manifest('xr.yaml'))
        uid = self.get(XR)['metadata']['uid']
        def exercise():
            ready()
            require(owned(self.get('configmap/drill')) and owned(self.get('deployment/sandbox')), 'XR does not own composed resources')
            mounted('healthy')
            phase('incident',reject=True)
            def drill():
                phase('provision')
                if interrupt:
                    raise InterruptedError('requested interruption after provisioning')
                phase('healthy')
                self.k('patch',XR,'--type=merge','-p','{"spec":{"scenario":"incident"}}',namespace=NS)
                mounted('incident')
                ready()
                phase('healthy',reject=True)
                phase('incident')
            lifecycle(drill,lambda:phase('cleanup'))
            old = self.get('configmap/drill')
            if action == 'verify':
                foreign = {'metadata':{'ownerReferences':[{'uid':'foreign','controller':True}]}}
                require(not owned(foreign), 'foreign ConfigMap accepted')
            require(owned(old) and old['data']['runId']==self.run, 'foreign ConfigMap; refusing deletion')
            self.k('delete','configmap/drill','--wait=true','--timeout=60s',namespace=NS)
            new = observe(lambda:self.get('configmap/drill'), lambda obj: owned(obj) and obj['metadata']['uid'] != old['metadata']['uid'], 'ConfigMap recreation')
            require(new['data']=={'runId':self.run,'scenario':'incident'}, 'restored data differs')
            ready()
            mounted('incident')
            print('Crossplane restored drill with a new UID and the same incident mount',flush=True)
        def remove_xr():
            obj = self.get(XR)
            require(obj and obj['metadata']['uid']==uid and obj['spec']['runId']==self.run, 'foreign XR; refusing deletion')
            self.k('delete',XR,'--wait=true','--timeout=180s',namespace=NS)
            observe(lambda: [self.get('configmap/drill'), self.get('deployment/sandbox')],lambda objs:not any(objs),'composed resources still present')
            print('XR and both composed resources removed',flush=True)
        lifecycle(exercise,remove_xr)

    def remove(self):
        if not self.nodes():
            require(not self.identity.exists(), 'owned cluster disappeared before teardown')
            return
        self.identify()
        self.call(CACHE/'kind','delete','cluster','--name',self.name,timeout=180)
        require(not self.nodes(),f'{self.name}: node remains after deletion')
        print('cluster removed; no owned node remains',flush=True)


def cluster(row, ref, run, action, images, interrupt=False):
    require(all((CACHE/n).is_file() for n in ('kind','helm','kubectl','crossplane-2.5.0.tgz')), 'run lab prepare for this project')
    with tempfile.TemporaryDirectory(dir=CACHE,prefix='sre-'+run+'-') as tmp:
        directory = Path(tmp)
        (directory/'request.json').write_text(json.dumps({'run':run,'runner':ref,'images':images}))
        (directory/'kind.yaml').write_text('kind: Cluster\napiVersion: kind.x-k8s.io/v1alpha4\nnetworking:\n  apiServerAddress: 127.0.0.1\nnodes:\n  - role: control-plane\n')
        session = Session(directory)
        session.fresh()
        def run_cluster():
            scope = [] if delegated() else ['systemd-run','--scope','--user','-p','Delegate=yes']
            ansible('cluster',run_dir=tmp,cluster_name=session.name,cache_dir=str(CACHE),node_image=LOCK['node'],delegated=scope)
            session.sandbox(ROOT.parent/row['repo'],action,interrupt)
        lifecycle(run_cluster,session.remove)


if __name__ == '__main__':
    op, path = sys.argv[1:]
    session = Session(path)
    if op == 'preflight':
        preflight('kind')
        require(delegated(), 'cgroup delegation required: systemd-run --scope --user -p Delegate=yes')
        session.fresh()
    elif op == 'bootstrap':
        try:
            session.bootstrap()
        except Exception:
            if session.bound:
                for ns in ('kube-system','crossplane-system'):
                    try:
                        print(session.k('get','pods','-o','wide',namespace=ns), file=sys.stderr)
                        if ns == 'crossplane-system':
                            print(session.k('logs','deployment/crossplane','-c','crossplane','--tail=5',namespace=ns)[-650:], file=sys.stderr)
                            func = session.get('function.pkg.crossplane.io/'+FUNCTION, None)
                            for condition in (func or {}).get('status',{}).get('conditions',[]):
                                print(condition['type'],condition['status'],condition.get('message','')[:400],file=sys.stderr)
                        events = json.loads(session.k('get','events','--field-selector=type=Warning','-o','json',namespace=ns))
                        for event in events['items'][-4:]:
                            print(event['reason'], event.get('message','')[-350:], file=sys.stderr)
                    except RuntimeError as exc:
                        print('diagnostics:',exc,file=sys.stderr)
            raise
    else:
        sys.exit('unknown cluster task')
