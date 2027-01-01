"""Run only with a disposable CUTRANS_HOME under the managed task."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

DIST = Path(sys.argv[1]).resolve()
SDK = DIST / "SDK"
BIN = DIST / "Cutrans 0.46.app/Contents/MacOS"
HEAD = BIN / "cutrans-headless"
PROOF = Path(os.environ['CUTRANS_PROOF_DIR'])
sys.path.insert(0, str(SDK))
from client import install_services, Client, ToolError

DEPTH = int(os.environ.get("MOSS_SEASONS", 6400000000))
NAME = "苔藓织谱"


def now():
    return time.clock_gettime_ns(time.CLOCK_MONOTONIC)


def next_row(row):
    # Independent, needle-by-needle implementation of rule 30.
    return ''.join('X' if (row[i-1] == 'X') ^ ('X' in (row[i], row[(i+1)%64]))
                   else '.' for i in range(64))


def test(tmp):
    home = tmp / "h"
    package = tmp / "fen.moss.cti"
    subprocess.run([sys.executable, "-B", SDK / "pack.py", Path(__file__).resolve().parent,
                    package], check=True)
    install_services(HEAD, home, SDK.parent / "Plugins")
    with Client(HEAD, home=home, mode='isolated') as author:
        author.call("install", path=str(package))
        author.call("env.create", environment=NAME)
        space = author.call("open", environment=NAME)['space']
        cid = author.call("create", space=space, plugin="fen.moss", values={"note":"西岭", "seeds":27})['id']
        author.call("env.flush", space=space)

    ready, log = tmp / 'ready.json', tmp / 'desktop.log'
    reset = tmp / 'reset.json'
    img = tmp / 'moss.png'
    script = (f'id:composition/{cid};id:tab/inspector;targets:{ready};'
              f'live:2;id:reset/note;targets:{reset};live:20')
    with log.open('wb') as fd:
        desk = subprocess.Popen([BIN / 'cutrans', '--studio', '--silent', '--environment', NAME,
                                 f'--nanoui-snapshot={img}', f'--nanoui-script={script}'],
                                env=dict(os.environ, CUTRANS_HOME=str(home)), stderr=fd)

    def event(search):
        until = now() + 10_000_000_000
        while desk.poll() is None and now() < until:
            result = search()
            if result:
                return result
            time.sleep(.01)
        raise RuntimeError(log.read_text()[-2048:])

    def stamp(phase, seed, depth):
        prefix = f'MOSS {phase} {seed} {depth} '
        return event(lambda: next((line.split()
                                   for line in log.read_text().splitlines()
                                   if line.startswith(prefix)), None))

    evidence = {'seasons': DEPTH, 'clock': 'CLOCK_MONOTONIC ns', 'runs': []}
    try:
        event(ready.exists)
        with ExitStack() as stack, ThreadPoolExecutor(max_workers=1) as pool:
            a, b, c = [stack.enter_context(Client(HEAD, home=home, mode='attach')) for _ in range(3)]
            spaces = [[x['space'] for x in client.call('env.list')['spaces']
                       if x['environment'] == NAME] for client in (a,b,c)]
            assert spaces[0] == spaces[1] == spaces[2] and len(spaces[0]) == 1
            target = dict(space=spaces[0][0], id=cid)
            evidence.update(target=target, pids=[client.process.pid for client in (a,b,c)],
                            desktop_pid=desk.pid)
            for key, value, depth in [('note', '桥北', DEPTH), ('seeds', 91, DEPTH+1),
                                      (None, None, DEPTH+1)]:
                before = b.call('read', **target)
                seed = before['value']['seeds']
                run = {'before':before, 'field':key, 'depth':depth}
                evidence['runs'].append(run)
                future = pool.submit(a.call, 'observe', **target, request={'seasons':depth}, stats=True)
                run['begin'] = int(stamp('start',seed,depth)[-1])
                if key:
                    run['send'] = now()
                    patch = b.call('patch', **target, revision=before['revision'],
                                   patches=[dict(op='replace', path='/'+key, value=value)])
                    run['ack'] = now()
                    run['third'] = c.call('read', **target)
                    run['verified'] = now()
                    assert run['third']['revision'] == patch['revision'] == before['revision']+1
                    assert run['third']['value'] == dict(before['value'], **{key:value})
                if key == 'note':
                    event(reset.exists)
                    run['after_reset'] = c.call('read', **target)
                    run['gui_verified'] = now()
                    assert run['after_reset']['value'] == dict(before['value'], note='泉边')
                    assert run['after_reset']['revision'] == patch['revision']+1
                try:
                    obs = future.result(timeout=15)
                except ToolError as exc:
                    assert key == 'seeds' and exc.payload['err'] == 'StaleInput'
                    run['error'] = exc.payload
                else:
                    assert key != 'seeds'
                    run.update(stitches=obs['value']['stitches'], revision=obs['revision'],
                               renders=obs['stats']['renders'])
                    assert run['renders'] == 1 and run['revision'] == before['revision']
                logged = stamp('end',seed,depth)
                run.update(end=int(logged[-1]), computed=logged[-2])
                assert run.get('stitches', run['computed']) == run['computed']
                print(run,flush=True)
                if key:
                    assert run['begin'] < run['send'] <= run['ack'] <= run['verified'] < run['end']
            old, changed, fresh = evidence['runs']
            assert old['verified'] < old['gui_verified'] < old['end']
            assert next_row(old['stitches']) == changed['computed'] != fresh['stitches']
            saved = c.call('env.flush', space=target['space'])
            assert saved['savedRevision'] == fresh['revision']
            evidence['saved'] = saved
        assert desk.wait(timeout=30) == 0 and img.stat().st_size
        (PROOF / 'moss.json').write_text(json.dumps(evidence,ensure_ascii=False,indent=2)+'\n')
        img.replace(PROOF / 'moss.png')
    finally:
        if desk.poll() is None:
            desk.terminate()
            desk.wait()


with TemporaryDirectory(dir=os.environ['CUTRANS_SCRATCH_DIR']) as tmp:
    test(Path(tmp))
