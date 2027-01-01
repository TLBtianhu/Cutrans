"""Build from a frozen SDK and exercise the installed plug-ins in an empty user home."""
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import zlib

HERE = Path(__file__).resolve().parent
SDK = Path(sys.argv[1]).resolve()
BIN = SDK.parent / 'Cutrans 0.46.app/Contents/MacOS'
PROOF = Path(os.environ['CUTRANS_PROOF_DIR'])
sys.path.insert(0, str(SDK))
from client import install_services, Client, ToolError


def prepare(c, work):
    for source in [SDK / 'deps/ct.media', HERE / 'reed.gate', HERE / 'reed.slitscan']:
        out = work / (source.name + '.cti')
        subprocess.run([sys.executable, '-B', SDK / 'pack.py', source, out,
                        *([] if source.name == 'ct.media' else ['--lib', SDK / 'deps/ct.media'])],
                       cwd=work, check=True)
        c.call('install', path=str(out))
    c.call('env.create', environment='判读')
    space = c.call('open', environment='判读')['space']

    def new(plugin, title, **values):
        return c.call('create', space=space, plugin=plugin, title=title, values=values)['id']

    gate = new('reed.gate', '越线校准片')
    first = new('reed.slitscan', '分解越线动作', source=gate, bands=3, step=125)
    second = new('reed.slitscan', '重采样', source=first, bands=3, step=250, gate=100)
    c.call('env.flush', space=space)
    return space, gate, first, second


def rgba(out, width, height):
    # The MCP encoder writes 8-bit RGBA PNG, non-interlaced filter 0.
    data = base64.b64decode(out['image'])
    assert data[24:29] == bytes([8, 6, 0, 0, 0])
    i = 8
    chunks = []
    while i < len(data):
        length = int.from_bytes(data[i:i+4], 'big')
        if data[i+4:i+8] == b'IDAT':
            chunks.append(data[i+8:i+8+length])
        i += length + 12
    raw = zlib.decompress(b''.join(chunks))
    stride = 1 + 4 * width
    assert len(raw) == height * stride and not any(raw[::stride])
    return [raw[i+1:i+stride] for i in range(0, len(raw), stride)]


def verify(c, space, gate, first, second):
    revision = c.call('env.status', space=space)['revision']
    slot = dict(space=space, observer='reed', viewId='gate')
    path = '/source'

    def locate(parent, *, reverse=False, branch=None, **point):
        request = dict(position=point, reverse=reverse)
        if branch is not None:
            request['branch'] = branch
        hit = c.call('locate', space=space, id=parent, path=path, request=request)
        assert hit['revision'] == revision and hit['mode'] == 'custom'
        assert hit['source'] == (first if parent == second else gate)
        return hit['positions']

    choices = locate(second, t=0)
    assert choices == [dict(position=dict(t=i*.25), branch=f's{i:02}') for i in range(3)]
    assert locate(second, branch='s03', t=1) == []
    assert locate(second, signal='audio', t=1) == []
    assert locate(first, t=1, reverse=True, x=0, y=0, width=37, height=9) == []
    assert len(locate(first, t=1, reverse=True, x=18, y=0, width=37, height=9)) == 3
    assert locate(first, t=0, reverse=True, branch='s02') == [dict(position=dict(t=-.25), branch='s02')]

    near, = locate(second, t=0, x=11.999999999999998, y=0, width=37, height=9)
    assert near['branch'] == 's00' and 36 < near['position']['x'] < 37

    evidence = []
    for w in (1, 2, 3, 37, 38, 85):
        h = 9
        t = .125

        def observe(comp, at):
            return c.call('observe', space=space, id=comp, stats=True,
                          request=dict(t=at, width=w, height=h))

        out = observe(second, t)
        rows = rgba(out, w, h)
        samples = out['stats']['samples']
        bands = [i for i in range(3) if (i+1)*w//3 > i*w//3]
        def times(comp):
            return [s['request']['t'] for s in samples if s['id'] == comp]

        assert times(first) == [t + .25*i for i in bands]
        # Outer gate is 100%, so each strip lands entirely on the rightmost
        # third of the inner picture. No other inner exposure may be sampled.
        assert times(gate) == [t + .25*i + .125*2 for i in bands]
        for child in (first, gate):
            reads = [s for s in samples if s['id'] == child]
            assert [s['bytes'] for s in reads] == [
                ((i+1)*w//3 - i*w//3)*h*4 for i in bands]
        sources = {at: rgba(observe(gate, at), w, h) for at in set(times(gate))}
        for column in range(w):
            at, x = t, column + .25
            for parent, step in [(second, .25), (first, .125)]:
                request = dict(t=at, x=x, y=8.5, width=w, height=h)
                hit, = locate(parent, **request)
                i = next(i for i in bands if x < (i+1)*w//3)
                assert hit['branch'] == f's{i:02}' and hit['position']['t'] == at + i*step
                assert hit['position']['y'] == 8.5 and 0 <= hit['position']['x'] < w
                back, = locate(parent, **hit['position'], branch=hit['branch'], reverse=True)
                assert back == dict(position=request, branch=hit['branch'])
                at, x = hit['position']['t'], hit['position']['x']
            px = int(x) * 4
            for row, original in zip(rows, sources[at]):
                assert row[column*4:column*4+4] == original[px:px+4]
        evidence.append(dict(width=w, pixels=w*h, inner=times(first), source=times(gate)))

    def enter(parent, *, branch=None, choice=None, **point):
        request = {} if not point else dict(position=point)
        if branch is not None:
            request['branch'] = branch
        if choice is not None:
            request['choice'] = choice
        return c.call('nav.enter', **slot, id=parent, path=path, request=request, revision=revision)

    ambiguous = enter(second, t=0)
    assert ambiguous['ambiguous'] and ambiguous['positions'] == choices
    assert c.call('nav.state', **slot)['depth'] == 0
    a = enter(second, t=0, choice=1)
    b = enter(first, choice=2)
    assert (a['id'], a['position']['t'], a['depth'], a['branch']) == (first, .25, 1, 's01')
    assert (b['id'], b['position']['t'], b['depth'], b['branch']) == (gate, .5, 2, 's02')
    d = c.call('nav.back', **slot, request=dict(sync=True, position=dict(t=1.75)))
    e = c.call('nav.back', **slot, request=dict(sync=True))
    assert (d['id'], d['position']['t'], d['depth']) == (first, 1.5, 1)
    assert (e['id'], e['position']['t'], e['depth']) == (second, 1.25, 0)

    try:
        enter(second, t=1, branch='s03')
    except ToolError as err:
        assert err.payload['err'] == 'NoLocation'
    else:
        raise AssertionError('Unexpected branch accepted')

    for x, expected in [(11.999, 's00'), (12, 's01'), (24, 's02'), (36.75, 's02')]:
        chosen = enter(second, t=.875, x=x, y=4, width=37, height=9)
        assert chosen['branch'] == expected and chosen['depth'] == 1
        back = c.call('nav.back', **slot)
        assert back['position']['t'] == .875 and back['id'] == second and back['depth'] == 0
    status = c.call('env.status', space=space)
    assert revision == status['revision'] == status['savedRevision'] and not status['pending']
    return dict(revision=revision, samples=evidence, choices=choices, path=[a, b, d, e])


def desktop(work, home, second, revision, theme):
    steps = ['id:composition/' + str(second), 'id:tab/inspector',
             'id:source/source', 'targets:' + str(work / 'choice.json'),
             'id:navigation/choice/1', 'snap:' + str((PROOF if theme == 'light' else work) / 'slitscan.png'),
             'id:source/source', 'targets:' + str(work / 'inner.json'),
             'snap:' + str(PROOF / f'choice-{theme}.png'), 'id:navigation/choice/2',
             'id:transport/seek', 'type:1.75', 'key:enter',
             'id:stage/syncBack', 'id:stage/syncBack', 'id:tab/stage']
    if theme == 'dark':
        steps.insert(0, 'resize:980x680')
    run = subprocess.run([BIN / 'cutrans', '--studio', '--silent', '--environment', '判读',
                          '--nanoui-' + theme, '--nanoui-script=' + ';'.join(steps),
                          '--nanoui-snapshot=' + str(PROOF / f'slitscan-{theme}.png')],
                         cwd=work, env=dict(os.environ, CUTRANS_HOME=str(home)), check=True,
                         text=True, stdout=subprocess.PIPE, timeout=90)
    state = json.loads(run.stdout)
    keys = ['id', 'revision', 'time', 'depth']
    assert [state[key] for key in keys] == [second, revision, 1.25, 0]
    result = {k: state[k] for k in keys}
    for name, times in [('choice', (0, .25, .5)), ('inner', (.25, .375, .5))]:
        rows = json.loads((work / (name + '.json')).read_text())
        labels = [row['label'] for row in rows if row['available']
                  and row['id'].startswith('navigation/choice/')]
        assert len(labels) == 3
        for i, (label, expected) in enumerate(zip(labels, times)):
            assert f'{expected:.3f}' in label and f's{i:02}' in label
        result[name] = labels
    return result


with tempfile.TemporaryDirectory(dir=os.environ['CUTRANS_SCRATCH_DIR']) as tmp:
    work = Path(tmp)
    home = work / 'user'
    os.environ['TMPDIR'] = str(work)
    install_services(BIN / 'cutrans-headless', home, SDK.parent / "Plugins")
    with Client(BIN / 'cutrans-headless', home=home, mode='isolated') as c:
        space, gate, first, second = prepare(c, work)
        result = verify(c, space, gate, first, second)
    result['desktop'] = {theme: desktop(work, home, second, result['revision'], theme)
                         for theme in ['light', 'dark']}
    with Client(BIN / 'cutrans-headless', home=home, mode='isolated') as c:
        space = c.call('open', environment='判读')['space']
        stress = c.call('create', space=space, plugin='reed.slitscan',
                        values=dict(source=gate, bands=16, step=.1))['id']
        locations = c.call('locate', space=space, id=stress, path='/source')['positions']
        assert len(locations) == 16 and locations[-1] == dict(position=dict(t=.0015), branch='s15')
        c.call('env.flush', space=space)
    steps = ['resize:980x680', 'id:composition/' + str(stress), 'id:tab/inspector',
             'id:source/source', 'targets:' + str(work / 'stress.json'),
             'snap:' + str(PROOF / 'stress.png'), 'id:navigation/choice/4',
             'id:tab/stage', 'targets:' + str(work / 'selected.json')]
    run = subprocess.run([BIN / 'cutrans', '--studio', '--silent', '--environment', '判读',
                          '--nanoui-dark', '--nanoui-script=' + ';'.join(steps),
                          '--nanoui-snapshot=' + str(work / 'choice4.png')],
                         cwd=work, env=dict(os.environ, CUTRANS_HOME=str(home)), check=True,
                         text=True, stdout=subprocess.PIPE, timeout=90)
    state = json.loads(run.stdout)
    assert state['id'] == gate and state['depth'] == 1
    assert state['time'] == locations[4]['position']['t'] == .0004
    labels = [row['label'] for row in json.loads((work / 'stress.json').read_text())
              if row['available'] and row['id'].startswith('navigation/choice/')]
    assert len(labels) >= 5, labels
    for i, label in enumerate(labels):
        assert f"{locations[i]['position']['t']:.4f} 秒" in label and f"s{i:02}" in label, label
    ruler, = [row["value"] for row in json.loads((work / "selected.json").read_text())
              if row["id"] == "transport/ruler"]
    assert ruler == "0.0004 s", ruler
    result['submillisecond'] = dict(positions=locations, visible=labels, s04=state['time'], ruler=ruler)
    (PROOF / 'slitscan.json').write_text(json.dumps(result, indent=2, ensure_ascii=False) + '\n')
    print('Verified', sum(record['pixels'] for record in result['samples']), 'pixels', result['desktop'])
