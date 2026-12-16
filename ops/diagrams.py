import hashlib
import json
from pathlib import Path
import re
import shutil
import tempfile
import zipfile

from audit import passed_gates, receipts
from catalog import CACHE, ROOT
from setup_lab import LOCK, command, exists, fetch, pull, sha

ARCHIVE = CACHE / 'archify.zip'
RECIPE = ROOT / 'ops/render.Containerfile'
RENDER = CACHE / 'renderer.json'


def renderer_id():
    inputs = (LOCK['renderer'], LOCK['rendererPackages'], LOCK['files']['archify'], sha(RECIPE))
    return 'localhost/sre-archify:' + hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()[:32]


def prepare_archify():
    changed = fetch('archify', ARCHIVE)
    changed |= pull(LOCK['renderer'])
    tag = renderer_id()
    if not exists(tag):
        with tempfile.TemporaryDirectory(dir=CACHE) as tmp:
            with zipfile.ZipFile(ARCHIVE) as archive:
                archive.extractall(tmp)
            packages = ' '.join(k + '=' + v for k,v in LOCK['rendererPackages'].items())
            command('podman', 'build', '--pull=never', '--http-proxy=false', '--quiet', '-f', RECIPE,
                    '--build-arg', 'BASE=' + LOCK['renderer'], '--build-arg', 'PACKAGES=' + packages,
                    '--tag', tag, tmp, timeout=900)
        changed = True
    image_id = command('podman', 'image', 'inspect', tag, '--format', '{{.Id}}', capture=True)
    record = {'image':tag, 'id':image_id}
    if RENDER.exists():
        old = json.loads(RENDER.read_text())
        if old['image'] == tag and old != record:
            raise RuntimeError('renderer identity changed')
    if changed or not RENDER.exists():
        RENDER.write_text(json.dumps(record))
        changed = True
    return changed


def render(tree, stem):
    if not RENDER.exists():
        raise RuntimeError('missing renderer: run ./lab prepare index')
    record = json.loads(RENDER.read_text())
    if record['image'] != renderer_id() or command('podman','image','inspect',record['image'],'--format','{{.Id}}',capture=True) != record['id']:
        raise RuntimeError('renderer identity differs from preparation')
    root = tree / 'architecture'
    if root.resolve() != root:
        raise ValueError('unsafe architecture directory')
    source = root / (stem + '.architecture.json')
    if not source.is_file() or source.is_symlink():
        raise ValueError('missing or unsafe diagram: ' + stem)
    saved = CACHE / 'receipts' / root.relative_to(ROOT.parent)
    saved.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=CACHE) as tmp:
        stage = Path(tmp)
        shutil.copyfile(source, stage / source.name)
        def isolated(*args, ok=(0,)):
            return command('podman', 'run', '--rm', '--pull=never', '--http-proxy=false', '--network=none',
                           '--userns=keep-id:uid=10001,gid=10001', '--user=10001:10001', '--shm-size=256m',
                           '--tmpfs=/tmp:rw,nosuid,nodev,mode=1777,size=512m',
                           '-v', tmp + ':/stage:Z', record['id'], *args, capture=True, ok=ok, timeout=150)

        def invoke(tool, *args):
            return isolated('node', '/opt/archify/bin/' + tool, *args, ok=(0,1,2) if tool == 'archify.mjs' else (0,))
        result = invoke('archify.mjs', 'finalize', 'architecture', source.name, stem+'.html',
                        '--quality', 'showcase', '--out-dir', 'review', '--json')
        report_file = saved / (stem + '.finalize.json')
        report_file.write_text(result)
        report = json.loads(result)
        if not passed_gates(report):
            raise RuntimeError(f"{stem}: Archify {report.get('failedStage') or 'gate'} failed. Inspect the private finalize receipt.")
        invoke('export-svg.mjs', stem + '.html', stem + '.svg', 'auto')
        svg = (stage / (stem + '.svg')).read_text()
        if not svg.strip().endswith('</svg>') or '<svg' not in svg or sha(source) != sha(stage/source.name):
            raise RuntimeError(f'{stem}: incomplete SVG or input changed during render')
        view = re.search(r'viewBox="0 0 ([\d.]+) ([\d.]+)"', svg)
        if not view:
            raise RuntimeError(f'{stem}: missing SVG dimensions')
        width, height = map(float, view.groups())
        (stage / 'readme.html').write_text(f'<!doctype html><body style="margin:0"><img style="max-width:860px" src="{stem}.svg">')
        isolated('chromium', '--headless', '--hide-scrollbars', '--disable-gpu', '--screenshot=/stage/readme.png',
                 f'--window-size={min(860, int(width)+1)},{int(height*min(1,860/width))+2}', 'file:///stage/readme.html')
        (stage / 'readme.png').replace(saved / (stem + '.png'))
        for ext in ('.html','.svg'):
            (stage / (stem + ext)).replace(root / (stem + ext))
        receipt = dict(files=receipts(root/stem), tool='3.3.5', passed=True, image=record['id'], report=sha(report_file))
        (saved / (stem + '.json')).write_text(json.dumps(receipt))
        print(f'{stem}: validated, delivered, strict and browser checks passed; SVG exported')


def diagram(row, tree):
    for stem in (['portfolio'] if row['id']=='index' else ['local','production'] if row['runtime']=='kind' else ['local']):
        render(tree, stem)
