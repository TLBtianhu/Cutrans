"""Exercise only a released SDK and its matching signed binaries."""
from base64 import b64decode
from contextlib import contextmanager
from hashlib import sha256
import json
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
DIST = Path(sys.argv[1]).resolve()
SDK = DIST / 'SDK'
PROGRAM = DIST / 'Cutrans 0.46.app/Contents/MacOS'
EXE = PROGRAM / 'cutrans-headless'
PROOF = Path(os.environ['CUTRANS_PROOF_DIR']).resolve()
sys.path.insert(0, str(SDK))
from client import Client, install_services

events = []


def record(label, result):
    print(label, result.get('status', result) if isinstance(result, dict) else result, flush=True)
    events.append({'step': label, 'data': result})


@contextmanager
def running(command, **kw):
    proc = subprocess.Popen(command, **kw)
    try:
        yield proc
    finally:
        if proc.stdin:
            proc.stdin.close()
        try:
            code = proc.wait(8)
        except subprocess.TimeoutExpired:
            proc.terminate()
            code = proc.wait(10)
        if proc.stdout:
            proc.stdout.close()
        if not sys.exc_info()[0]:
            assert code == 0, code


@contextmanager
def owner():
    with running([EXE, 'serve'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as p:
        p.stdin.write('{"op":"service.list","args":{}}\n')
        p.stdin.flush()
        services = json.loads(p.stdout.readline())['services']
        record('services', services)
        assert not any(s['service'] == 'gui' for s in services)
        with Client(EXE, mode='attach') as mcp:
            yield mcp


@contextmanager
def window(directory, item):
    with tempfile.TemporaryDirectory(dir=directory) as folder:
        root = Path(folder)
        command = [PROGRAM / 'cutrans', 'frontend', 'tidal.window', item['space'],
                   str(item['id']), '--probe', root]
        with running(command, stdin=subprocess.DEVNULL) as p:
            i = 0

            def step(op, screenshot=None, **args):
                nonlocal i
                if i:
                    tmp = root / 'request'
                    tmp.write_text(json.dumps(dict(args, do=op)))
                    tmp.rename(root / f'{i}.in')
                if op == 'close':
                    assert p.wait(10) == 0
                    return
                result = root / f'{i}.out'
                until = time.monotonic() + 30
                while not result.exists():
                    assert p.poll() is None, p.returncode
                    assert time.monotonic() < until, op
                    time.sleep(.04)
                value = json.loads(result.read_bytes())
                image = root / 'frame.png'
                if image.exists():
                    value['pngSHA256'] = sha256(image.read_bytes()).hexdigest()
                record('AppKit ' + op, value)
                if screenshot:
                    shutil.copyfile(root / 'capture.png', PROOF / screenshot)
                i += 1
                return value

            try:
                yield step
            finally:
                if p.poll() is None:
                    step('close')


def original(m, item):
    r = m.call('observe', **item, request={'width': 800, 'height': 450})
    digest = sha256(b64decode(r['image'])).hexdigest()
    record('MCP projection', dict(pngSHA256=digest))
    if r['frame'] is not None:
        m.call('frame.release', space=item['space'], frame=r['frame'])
    return digest


def set_value(m, item, base, key, value):
    receipt = m.call('patch', **item, revision=base['revision'],
                     patches=[dict(op='replace', path='/' + key, value=value)])
    record('MCP patch', dict(field=key, value=value, revision=receipt['revision']))


def run(root):
    os.environ.update(CUTRANS_HOME=str(root / 'profile'), TMPDIR=str(root),
                      CLANG_MODULE_CACHE_PATH=str(root / 'modules'))
    os.chdir(root)
    scale = SDK / 'example/demo.scale'
    packages = [HERE / 'seascape', HERE / 'window', scale, SDK / 'example/demo.dial']
    for package in packages:
        archive = root / (package.name + '.cti')
        command = [sys.executable, '-B', SDK / 'pack.py', package, archive]
        if package.name == 'demo.dial':
            command.extend(['--lib', scale])
        subprocess.run(command, check=True)
    record('installed', install_services(EXE, os.environ['CUTRANS_HOME'], DIST / 'Plugins',
                                         services=['mcp', 'encode.png']))
    with owner() as m:
        for package in packages:
            m.call('install', path=str(root / (package.name + '.cti')))
        services = m.call('service.list')['services']
        record('black box services', services)
        assert {entry['service'] for entry in services} == {'mcp', 'frontend', 'encode.png'}
        m.call('env.create', environment='浮光')
        s = m.call('open', environment='浮光')['space']
        item = dict(space=s, id=m.call('create', space=s, plugin='tidal.seascape', title='海岸余晖')['id'])
        first = m.call('read', **item)
        record('MCP read', first)
        key = dict(space=s, observer='tidal', viewId=f"color-{item['id']}")
        with window(root, item) as ui:
            a = ui('start')
            assert not a['err'] and a['window'] > 0 and a['visible']
            assert a['pngSHA256'] == original(m, item)
            assert a['keys'] == ['sun', 'warmth']
            view = m.call('view.attach', **key)
            record('MCP attach', view)
            assert view['connections'] == 2
            ui('capture', 'begin.png')
            draft = ui('change', key='sun', value=78)
            assert m.call('read', **item) == first
            assert draft['pngSHA256'] != a['pngSHA256']
            assert ui('submit')['pngSHA256'] == draft['pngSHA256'] == original(m, item)
            second = m.call('read', **item)
            record('MCP after edit', second)
            assert second['value']['sun'] == 78
            set_value(m, item, second, 'warmth', 84)
            record('MCP cursor', m.call('view.update', **key, generation=view['generation'], position={'t': 2.5}))
            next_state = ui('reload')
            assert next_state['values']['warmth'] == 84 and next_state['view']['position']['t'] == 2.5
            assert next_state['pngSHA256'] == original(m, item) != draft['pngSHA256']
            ui('capture', 'after.png')
        alone = m.call('view.attach', **key)
        record('MCP after window closed', alone)
        assert alone['connections'] == 1
        with window(root, item) as ui:
            reopened = ui('start')
            assert reopened['window'] != a['window']
            assert reopened['values'] == {'sun': 78, 'warmth': 84}
            assert reopened['view']['position']['t'] == 2.5 and reopened['view']['connections'] == 2
            assert reopened['pngSHA256'] == next_state['pngSHA256']
            ui('capture', 'reopen.png')
            ui('change', key='sun', value=44)
            set_value(m, item, reopened, 'sun', 33)
            rejected = ui('submit')
            assert rejected['err'] == 'Conflict' and rejected['draft'] == [dict(op='replace', path='/sun', value=44)]
            assert m.call('read', **item)['value']['sun'] == 33
            ui('capture', 'conflict.png')
            latest = ui('reload')
            assert not latest['draft'] and latest['values']['sun'] == 33
            ui('change', key='sun', value=44)
            set_value(m, item, latest, 'warmth', 67)
            merged = ui('submit')
            assert merged['values'] == {'sun': 44, 'warmth': 67}
            final = original(m, item)
            assert merged['pngSHA256'] == final
        dial = dict(space=s, id=m.call('create', space=s, plugin='demo.dial', title='刻度检查')['id'])
        with window(root, dial) as ui:
            readout = ui('start')
            assert readout['keys'] == ['amount'] and readout['heading'] == '刻度检查'
            assert json.loads(readout['text'])['fraction'] == .25
            assert json.loads(ui('change', key='amount', value=.625)['text'])['fraction'] == .625
            assert ui('submit')['values'] == dict(amount=.625)
            check = m.call('observe', **dial)['value']
            record('MCP demo.dial', check)
            assert check['fraction'] == .625
            ui('capture', 'dial.png')
        deps = m.call('state', space=s)['packages']
        record('environment dependencies', sorted(deps))
        assert set(deps) == {'tidal.seascape', 'demo.scale', 'demo.dial'}
        saved = m.call('env.flush', space=s)
        record('saved', saved)
        assert saved['revision'] == saved['savedRevision'] and not saved['error']
    with owner() as m:
        item['space'] = m.call('open', environment='浮光')['space']
        persisted = m.call('read', **item)
        record('MCP from disk', persisted)
        assert persisted['revision'] == saved['revision']
        assert persisted['value'] == merged['values'] and original(m, item) == final
        with window(root, item) as ui:
            fresh = ui('start')
            assert fresh['view']['position'] == {} and fresh['pngSHA256'] == final
            ui('capture', 'from-disk.png')
    (PROOF / 'results.json').write_text(json.dumps(events, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(dir=os.environ['CUTRANS_SCRATCH_DIR']) as tmp:
        run(Path(tmp).resolve())
