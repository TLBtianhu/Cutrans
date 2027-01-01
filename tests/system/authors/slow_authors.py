"""Run the independent examples, unmodified, in one desktop with five attached operators."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services

SDK = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(SDK))
from client import Client, ToolError

ROOT = Path(__file__).resolve().parents[3]
EXAMPLES = ROOT / 'examples/slow_callbacks'
DESKTOP = SDK.parent / 'Cutrans 0.49.app/Contents/MacOS/cutrans'
HOST = DESKTOP.with_name('cutrans-headless')
PROOF = Path(os.environ['CUTRANS_PROOF_DIR'])
ENV = '同一编辑空间'


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def setup(work):
    packages = {}
    prepare_services(HOST, os.environ["CUTRANS_HOME"])
    with Client(HOST, mode='isolated') as client:
        for folder in ['flax', 'amber', 'quartz/quartz.core', 'quartz/quartz.scan']:
            src = EXAMPLES / folder
            cti = work / (src.name + '.cti')
            libs = ['--lib', src.parent/'quartz.core'] if src.name == 'quartz.scan' else []
            subprocess.run([sys.executable, '-B', SDK/'pack.py', src, cti, *libs], check=True, cwd=work)
            packages[folder] = sha(cti)
            client.call('install', path=str(cti))
        client.call('env.create', environment=ENV)
        space = client.call('open', environment=ENV)['space']

        def create(plugin, **values):
            return client.call('create', space=space, plugin=plugin, values=values)['id']

        assert create('flax.warp', runs=[{'$id': key, 'length': n, 'name': key, 'warp': 0}
                                         for key, n in [('pine', 160), ('reed', 110)]]) == 1
        assert create('amber.strand', beads=3) == 2
        assert create('quartz.core') == 3
        assert create('quartz.scan', record=3) == 4
        client.call('env.flush', space=space)
    return packages


def wait_until(predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(.008)
    raise TimeoutError(predicate)


def run(log):
    with ExitStack() as connections, ThreadPoolExecutor(3) as workers:
        peers = [connections.enter_context(Client(HOST, mode='attach')) for i in range(5)]
        loom, canvas, lens, writer, reader = peers
        spaces = [c.call('open', environment=ENV)['space'] for c in peers]
        space, = set(spaces)
        rev = reader.call('state', space=space)['revision']
        plan = workers.submit(loom.call, 'action', space=space, id=1, revision=rev, name='plan',
                              args=dict(run='pine', stress=True))
        image = workers.submit(canvas.call, 'observe', space=space, id=2, editor='amber.strand/bench',
                               observer='sample', viewId='test', request=dict(width=173, height=61))
        mapping = workers.submit(lens.call, 'nav.enter', space=space, id=4, observer='source', viewId='test',
                                 path='/record', request=dict(position=dict(t=2)))
        wait_until(lambda: all(k in log.read_text() for k in ('FLAX pine begin', 'AMBER begin', 'QUARTZ begin')))
        assert not any(f.done() for f in (image, plan, mapping))
        checkpoints = []
        # Each probe reports either a wall or monotonic clock. Never subtract across them.
        def mark():
            checkpoints.append([time.time_ns(), time.clock_gettime_ns(time.CLOCK_MONOTONIC)])
        mark()
        for cid, path, value in ((1, '/runs/@reed/length', 175), (2, '/beads', 7), (4, '/bands', 14)):
            ack = writer.call('patch', space=space, id=cid, revision=rev,
                              patches=[dict(op='replace', path=path, value=value)])
            check = reader.call('read', space=space, id=cid, path=path)
            assert check['value'] == value and check['revision'] >= ack['revision']
            mark()

        def desk_edit():
            result = reader.call('read', space=space, id=4)
            return result if result['value']['heated'] else None

        gui = wait_until(desk_edit, 4)
        mark()
        assert gui['value']['bands'] == 14 and gui['revision'] == rev + 4
        assert not any(f.done() for f in (image, plan, mapping))
        assert plan.result(timeout=8)['revision'] == rev + 5
        nav = mapping.result(timeout=8)
        assert nav['id'] == 3 and nav['position']['t'] == 4
        try:
            image.result(timeout=8)
            raise AssertionError('obsolete image accepted')
        except ToolError as e:
            assert e.payload['err'] == 'StaleInput'
        last = reader.call('state', space=space)
        assert reader.call('env.flush', space=space)['savedRevision'] == last['revision'] == rev + 5
        return dict(pids=[p.process.pid for p in peers], space=space, initial=rev, revision=last['revision'],
                    checked=checkpoints, gui=gui, nav=nav, image='StaleInput')


def validate(data, log):
    text = log.read_text()
    for key, regex, index in [('loom', r'FLAX pine (begin|end) (\d+) (\d+) (\d+)', 1),
                              ('image', r'AMBER (begin|end) \d+ (\d+) 173 61 ', 0),
                              ('locate', r'QUARTZ (begin|end) (\d+)', 0)]:
        start, end = re.findall(regex, text)
        assert start[0] == 'begin' and end[0] == 'end'
        t0, t1 = int(start[1]), int(end[1])
        assert t1 - t0 >= 5_000_000_000 and all(t0 < mark[index] < t1 for mark in data['checked'])
        data[key + 'Timing'] = dict(start=t0, end=t1, clock=('realtime', 'monotonic')[index])
        if key == 'loom':
            data['threadNs'] = int(end[2]) - int(start[2])
            assert data['threadNs'] > 0 and int(end[3]) > 0
    with Client(HOST, mode='isolated') as c:
        s = c.call('open', environment=ENV)['space']
        state = c.call('state', space=s)
        values = [state['comps'][str(i)]['values'] for i in range(1, 5)]
        assert state['revision'] == data['revision'] == data['window']['revision']
        assert values[0]['runs'][0]['warp'] == 206 and values[0]['runs'][1]['length'] == 175
        assert values[1]['beads'] == 7 and values[3]['bands'] == 14 and values[3]['heated']
        data['reopened'] = values


def main(work):
    os.environ.update(HOME=str(work), TMPDIR=str(work), CFFIXED_USER_HOME=str(work),
                      CUTRANS_HOME=str(work/'profile'))
    os.environ.pop('CUTRANS_RUNTIME', None)
    packages = setup(work)
    log, targets = work/'log', work/'ready.json'
    script = f'id:composition/4;id:tab/inspector;targets:{targets};live:2;id:field/heated;live:0.5;id:tab/stage;live:4.5'
    cmd = [DESKTOP, '--studio', '--silent', '--environment', ENV, '--id', '4', '--nanoui-dark',
           '--nanoui-script='+script, '--nanoui-snapshot='+str(PROOF/'together.png')]
    with log.open('wb') as errors, subprocess.Popen(cmd, stderr=errors, stdout=subprocess.PIPE, cwd=work) as desk:
        try:
            wait_until(targets.exists, 12)
            data = run(log)
            output = desk.communicate(timeout=12)[0]
            assert desk.returncode == 0
            data.update(window=json.loads(output), desktop=sha(DESKTOP), host=sha(HOST), packages=packages,
                        archive=sha(SDK.parent/'Cutrans-SDK-0.49.zip'))
            validate(data, log)
        except BaseException:
            print(log.read_text()[-1500:])
            if desk.poll() is None:
                desk.terminate()
            raise
    (PROOF/'together.json').write_text(json.dumps(data, ensure_ascii=False, indent=2))
    print('PASS five clients, GUI, three independent slow plugins, CPU ns', data['threadNs'])


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(dir=os.environ['CUTRANS_SCRATCH_DIR']) as directory:
        main(Path(directory))
