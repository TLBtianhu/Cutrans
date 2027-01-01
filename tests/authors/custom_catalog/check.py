"""Exercise a stock catalogue with a standalone release and fresh user."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
RELEASE = Path(sys.argv[1]).resolve()
SDK = RELEASE / 'SDK'
BIN = RELEASE / 'Cutrans 0.49.app/Contents/MacOS'
HOST = BIN / 'cutrans-headless'
PROOF = Path(os.environ['CUTRANS_PROOF_DIR'])
sys.path.insert(0, str(SDK))
from client import Client, ToolError, install_services

PACKAGES = ('press.stock', 'press.rack', 'press.reserve', 'press.cut', 'press.job')
ENV = '纸库'
REPORT = {}


def build(tmp):
    paths = []
    for name in PACKAGES:
        path = tmp / (name + '.cti')
        deps = ['--lib', paths[0]] if paths else []
        subprocess.run([sys.executable, '-B', SDK / 'pack.py', ROOT / name, path, *deps], check=True)
        paths.append(path)
    return paths


def add(name, plugin, **values):
    return {'op': 'create', 'as': name, 'plugin': 'press.' + plugin, 'values': values}


def ref(name):
    return {'$ref': name}


def roll(key, count, weight=100, group='linen'):
    return {'$id': key, 'paper': '象牙白', 'group': group, 'count': count, 'weight': weight}


def setup(c, home):
    c.call('env.create', environment=ENV)
    s = c.call('open', environment=ENV)['space']
    revision = c.call('state', space=s)['revision']

    def rack(name, count):
        return add(name, 'rack', rolls=[roll('linen', 0, 0, ''), roll('fine', count),
                                        roll('heavy', 35, 130), roll('pending', -1, 180)])
    steps = [rack('left', 23), rack('right', 53),
             add('reserve', 'reserve', rack=ref('left'), hold=3),
             add('cut', 'cut', supply=ref('reserve')),
             add('job', 'job', stock=ref('cut'), lot='fine')]
    plan = dict(space=s, revision=revision, steps=steps)
    next_file = home / 'Environments' / ENV / 'next'
    before = next_file.read_bytes()
    trial = c.call('transaction', **plan, preview=True)
    assert c.call('state', space=s)['revision'] == revision and before == next_file.read_bytes()
    saved = c.call('transaction', **plan)
    assert trial['ids'] == saved['ids']
    REPORT['initial'] = saved['ids']
    return s, saved['ids']


def reject(label, code, call, *args, **kwargs):
    try:
        call(*args, **kwargs)
    except ToolError as exc:
        print(label, exc)
        REPORT[label] = exc.payload
        assert exc.payload['err'] == code, exc
        return
    raise AssertionError(f'Unexpected success: {label}')


def replace(path, value):
    return dict(op='replace', path=path, value=value)


def check_job(c, s, job, key, n):
    result = c.call('observe', space=s, id=job)['value']
    assert result['lot']['$id'] == key and result['copies'] == n and result['sheets'] == 8 * n, result
    return result


def exercise(c, s, ids):
    left, right, reserve, cut, job = (ids[k] for k in ('left', 'right', 'reserve', 'cut', 'job'))

    def revision():
        return c.call('state', space=s)['revision']

    def catalog(i=cut, **query):
        return c.call('catalog', space=s, id=i, collection='lots', query=query)['items']

    def patch(*changes):
        return c.call('patch', space=s, id=left, revision=revision(), patches=changes)

    def keys():
        return [item['$id'] for item in catalog()]

    lots = catalog()
    assert lots == catalog(reserve) == catalog(left) == catalog(right)
    assert keys() == ['linen', 'fine', 'heavy', 'pending']
    assert lots[1] == {'$id': 'fine', 'name': '象牙白', 'parent': 'linen', 'gsm': 100}
    assert catalog(parent='linen', field='gsm', until=130, **{'from': 100}) == [lots[1]]
    result = c.call('candidates', space=s, id=job, path='/lot')
    assert result['scope'] == f'#{cut}/lots'
    choices = result['items']
    assert [item['value'] for item in choices] == keys()
    assert len({item['label'] for item in choices}) == 4
    REPORT['catalog'] = lots
    REPORT['labels'] = {i['value']: i['label'] for i in choices}
    groups = c.call('candidates', space=s, id=left, path='/rolls/@fine/group')
    assert groups['scope'] == '/rolls' and groups['items'][1:] == choices
    ports = c.call('capabilities', space=s, id=left)['consumers']
    assert {p['plugin'] for p in ports if p['insertable'] and p['forwards'] == ['lots']} == {
        'press.reserve', 'press.cut'}
    affected = c.call('impact', space=s, id=reserve, path='/rack')['affected']
    assert affected == [dict(id=job, path='/lot', value='fine', collection='lots', source=cut)]
    REPORT['affected'] = affected
    stats = c.call('observe', space=s, id=job, stats=True)['stats']
    assert not stats['truncated']
    assert [(t['id'], t['request']) for t in stats['samples']] == [
        (left, {'keys': ['fine']}), (reserve, {'keys': ['fine']}), (cut, {'keys': ['fine']}), (job, {})]
    REPORT['samples'] = stats['samples']
    REPORT['before'] = check_job(c, s, job, 'fine', 10)
    reject('unverified', 'PluginFailed', c.call, 'observe', space=s, id=cut)
    assert '还未盘点' in REPORT['unverified']['message']
    request = dict(keys=['heavy', 'fine', 'absent'])
    assert c.call('observe', space=s, id=cut, request=request)['value'] == [
        dict(key='fine', sheets=80), dict(key='heavy', sheets=128)]
    original = revision()
    for path, value, changed in [('/rolls/@heavy/count', 44, False),
                                 ('/rolls/@fine/memo', '仅内部可见', False),
                                 ('/rolls/@fine/count', 25, True),
                                 ('/rolls/@fine/paper', '棉白', True)]:
        preview = c.call('preview', space=s, id=left, revision=original,
                         target=job, compare=True, patches=[replace(path, value)])
        assert preview['comparison']['changed'] == changed
        REPORT.setdefault('preview', {})[path] = changed
    reject('deleteBound', 'DanglingMember', patch, dict(op='remove', path='/rolls/@fine'))
    assert revision() == original
    rows = c.call('read', space=s, id=left)['value']['rolls']
    patch(replace('/rolls', [rows[0], rows[2], rows[1], rows[3]]))
    assert keys() == ['linen', 'heavy', 'fine', 'pending']
    check_job(c, s, job, 'fine', 10)
    assert c.call('observe', space=s, id=cut, request=request)['value'] == [
        dict(key='heavy', sheets=128), dict(key='fine', sheets=80)]
    patch(dict(op='add', path='/rolls/-', value=dict(paper='白', group='linen', weight=120, count=45)))
    new_key = keys()[-1]
    assert len(keys()) == 5 and new_key not in ['fine', 'heavy', 'linen', 'pending']
    patch(dict(op='remove', path='/rolls/@' + new_key))
    assert len(keys()) == 4 and new_key not in keys()
    patch(replace('/rolls', rows))
    assert catalog() == catalog(right)
    plan = dict(space=s, revision=revision(), steps=[
        {'op': 'rebind', 'id': reserve, 'path': '/rack', 'from': left, 'to': right}])
    for preview in [True, False]:
        reject('unconfirmed' + str(preview), 'RebindRequired', c.call,
               'transaction', **plan, preview=preview)
    assert revision() == plan['revision']
    plan['steps'].append(dict(op='patch', id=job, patches=[replace('/lot', 'fine')]))
    c.call('transaction', **plan, preview=True)
    assert revision() == plan['revision']
    check_job(c, s, job, 'fine', 10)
    applied = c.call('transaction', **plan)
    REPORT['rebound'] = check_job(c, s, job, 'fine', 25)
    reject('stale', 'Conflict', c.call,
           'patch', space=s, id=job, revision=plan['revision'], patches=[replace('/lot', 'heavy')])
    c.call('undo', space=s, revision=applied['revision'])
    REPORT['undone'] = check_job(c, s, job, 'fine', 10)
    assert c.call('read', space=s, id=reserve)['value']['rack'] == left

    # Two consumers, same ultimate rack. Only the reserve operation changes.
    other = c.call('create', space=s, plugin='press.job', revision=revision(),
                   values=dict(stock=cut, lot='heavy'))['id']
    reroute = [add('spare', 'reserve', rack=left, hold=5),
               {'op': 'rebind', 'id': cut, 'path': '/supply', 'from': reserve, 'to': 'spare'},
               dict(op='patch', id=job, patches=[replace('/lot', 'fine')])]
    base = revision()
    reject('otherMember', 'RebindRequired', c.call, 'transaction',
           space=s, revision=base, steps=reroute, preview=True)
    assert revision() == base
    reroute.append(dict(op='patch', id=other, patches=[replace('/lot', 'heavy')]))
    trial = c.call('transaction', space=s, revision=base, steps=reroute, preview=True)
    actual = c.call('transaction', space=s, revision=base, steps=reroute)
    assert trial['ids'] == actual['ids']
    REPORT['newPath'] = [check_job(c, s, job, 'fine', 9), check_job(c, s, other, 'heavy', 15)]
    c.call('undo', space=s, revision=actual['revision'])
    check_job(c, s, job, 'fine', 10)
    check_job(c, s, other, 'heavy', 16)
    c.call('delete', space=s, id=other, revision=revision())

    c.call('env.create', environment='副本')
    dst = c.call('open', environment='副本')['space']
    for _ in range(5):
        c.call('create', space=dst, plugin='press.rack')
    copied = c.call('env.copy', space=dst, roots=[job], **{'from': s})['map']
    assert set(copied) == {str(i) for i in [left, reserve, cut, job]}
    assert all(copied[str(i)] != i for i in [left, reserve, cut, job])
    REPORT['copied'] = copied
    c.call('close', space=dst)
    dst = c.call('open', environment='副本')['space']
    check_job(c, dst, copied[str(job)], 'fine', 10)
    c.call('close', space=dst)
    saved = c.call('env.flush', space=s)
    assert saved['revision'] == saved['savedRevision'] == revision()
    c.call('close', space=s)
    return saved['revision']


def gui(home, ids, revision):
    target = home.parent / 'targets.json'
    chosen = home.parent / 'chosen.json'
    filtered = home.parent / 'filter.json'
    menu = f"option/lot:#{ids['cut']}/lots/"
    script = ['resize:760x560', f"id:composition/{ids['job']}", 'id:tab/inspector', 'id:field/lot',
              f'targets:{target}', f'snap:{PROOF / "menu.png"}',
              'id:filter/lot', 'type:@HEAVY', f'targets:{filtered}', f'snap:{PROOF / "filter.png"}', f'id:{menu}heavy',
              f'targets:{chosen}']
    proc = subprocess.run([BIN / 'cutrans', '--studio', '--silent', '--environment', ENV,
                           f'--nanoui-snapshot={PROOF / "chosen.png"}',
                           '--nanoui-script=' + ';'.join(script)],
                          env=dict(os.environ, CUTRANS_HOME=str(home)), timeout=60,
                          check=True, stdout=subprocess.PIPE)
    tree = json.loads(target.read_bytes())
    options = {item['id']: item for item in tree if item['id'].startswith(menu)}
    assert options[menu + 'fine']['selected'] and options[menu + 'heavy']['available']
    status = json.loads(proc.stdout)
    assert status['id'] == ids['job'] and status['revision'] == revision + 1
    REPORT['options'] = {key: item['label'] for key, item in options.items()}
    REPORT['closedField'] = next(item['value'] for item in json.loads(chosen.read_bytes())
                                 if item['id'] == 'field/lot')
    matches = [item for item in json.loads(filtered.read_bytes()) if item['id'].startswith(menu)]
    assert len(matches) == 1 and matches[0]['id'] == menu + 'heavy'
    assert matches[0]['label'] == REPORT['labels']['heavy'] == REPORT['closedField']
    assert REPORT['options'] == {menu + k: v for k, v in REPORT['labels'].items()}
    REPORT['filtered'] = matches[0]['label']


def offline(home, ids):
    folder = home / 'Environments' / ENV
    table = folder / 'environment.json'

    def file(i):
        return folder / 'Compositions' / f'{i}.cut'

    def change(i, **updates):
        path = file(i)
        data = json.loads(path.read_bytes())
        data['values'].update(updates)
        path.write_text(json.dumps(data, ensure_ascii=False))

    job = ids['job']
    with Client(HOST, home=home, mode='isolated') as c:
        s = c.call('open', environment=ENV)['space']
        REPORT['afterGUI'] = check_job(c, s, job, 'heavy', 16)
        c.call('close', space=s)
    origins = json.loads(table.read_bytes())['memberOrigins'][str(job)]
    assert len(origins['/lot#heavy']) == 64
    left = ids['left']
    rows = json.loads(file(left).read_bytes())['values']['rolls']
    rows[1], rows[2] = rows[2], rows[1]
    rows[1]['paper'] = '丝光'
    change(left, rolls=rows)
    with Client(HOST, home=home, mode='isolated') as c:
        s = c.call('open', environment=ENV)['space']
        result = check_job(c, s, job, 'heavy', 16)
        assert result['lot']['name'] == '丝光'
        REPORT['afterReorder'] = result
        names = c.call('candidates', space=s, id=job, path='/lot')['items']
        assert names[1] == dict(value='heavy', label='丝光')
        assert names[2] == dict(value='fine', label='象牙白 · @fine')
        c.call('close', space=s)
    path = home.parent / 'renamed.json'
    script = ['resize:760x560', f'id:composition/{job}', 'id:tab/inspector', f'targets:{path}',
              'id:field/lot', 'id:filter/lot', 'type:丝光', 'key:enter']
    subprocess.run([BIN / 'cutrans', '--studio', '--silent', '--environment', ENV, '--nanoui-dark',
                    f'--nanoui-snapshot={PROOF / "renamed.png"}', '--nanoui-script=' + ';'.join(script)],
                   env=dict(os.environ, CUTRANS_HOME=str(home)), timeout=60, check=True, stdout=subprocess.PIPE)
    REPORT['unique'] = next(i['value'] for i in json.loads(path.read_bytes()) if i['id'] == 'field/lot')
    assert REPORT['unique'] == '丝光'
    current = table.read_bytes()
    assert json.loads(current)['memberOrigins'][str(job)] == origins
    change(ids['reserve'], rack=ids['right'])
    edited = file(ids['reserve']).read_bytes()
    with Client(HOST, home=home, mode='isolated') as c:
        reject('offlineSameKey', 'RebindRequired', c.call, 'open', environment=ENV)
    assert table.read_bytes() == current and file(ids['reserve']).read_bytes() == edited
    change(job, lot='fine')
    with Client(HOST, home=home, mode='isolated') as c:
        s = c.call('open', environment=ENV)['space']
        REPORT['afterCUT'] = check_job(c, s, job, 'fine', 25)
        c.call('close', space=s)
    refreshed = json.loads(table.read_bytes())['memberOrigins'][str(job)]
    assert len(refreshed['/lot#fine']) == 64 and '/lot#heavy' not in refreshed
    with Client(HOST, home=home, mode='isolated') as c:
        s = c.call('open', environment=ENV)['space']
        check_job(c, s, job, 'fine', 25)
        c.call('close', space=s)


def main(tmp):
    packages = build(tmp)
    home = tmp / 'user'
    REPORT['release'] = RELEASE.name
    REPORT['check'] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    REPORT['source'] = {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
                        for p in sorted(ROOT.glob('press.*/*'))}
    first = PROOF / 'first.json'
    if first.exists():
        assert REPORT['source'] == json.loads(first.read_bytes())
    install_services(HOST, home, RELEASE / 'Plugins', services=['gui', 'mcp', 'encode.png'])
    with Client(HOST, home=home, mode='isolated') as c:
        for path in packages:
            assert c.call('install', path=str(path))['name'] == path.stem
        s, ids = setup(c, home)
        revision = exercise(c, s, ids)
    gui(home, ids, revision)
    offline(home, ids)
    (PROOF / 'catalog.json').write_text(json.dumps(REPORT, ensure_ascii=False, indent=2))
    print('PASS', PROOF / 'catalog.json')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(dir=os.environ['CUTRANS_SCRATCH_DIR']) as directory:
        main(Path(directory))
