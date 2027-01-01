"""Verify a frozen field implementation through one released SDK and its signed executables."""
import argparse
import json
import os
from pathlib import Path
import shutil
from statistics import median
import subprocess
import sys
import tempfile
import time

from freeze import here, proof, sha, scratch

package = 'lab.diffusion'
environment = '扩散'
base_path = proof / 'baseline.json'
base = json.loads(base_path.read_text())
size = base["cache_bytes"]
retained = size + 8  # one 64-bit pointer in Cached
for source, digest in base['sources'].items():
    assert sha(here / source) == digest, source


def resources(c, trim=False):
    raw = c.call('runtime.trim' if trim else 'runtime.resources', instances='all')
    assert raw['leases'] == raw['active'] == raw['scratch']['leaks'] == 0
    assert raw['knownBytes'] == raw['estimatedBytes'] == raw['unknownCount'] == 0
    assert raw['managedBytes'] == raw['bytes'] == raw['idleBytes'] == raw['idle'] * retained
    assert all(row['provider'] == package and row['bytes'] == retained and row['mode'] == 'shared'
               for row in raw['entries'])
    return {k: v for k, v in raw.items() if k not in ('device', 'limit', 'idleMs')}


def memory(pid):
    # macOS ps reports RSS in KiB. This is the whole process, independent of instance counters.
    return int(subprocess.check_output(['ps', '-p', str(pid), '-o', 'rss='])) * 1024


def sample(c, args, expected, stats=True):
    start = time.perf_counter_ns()
    r = c.call('observe', **args, stats=stats)
    ns = time.perf_counter_ns() - start
    assert r['value'] == dict(sum=expected) and r['id'] == args['id'], r
    if stats:
        s = r['stats']
        assert s['renders'] == 1 and s['memoHits'] == 0 and s['samples'][0]['id'] == args['id']
    return dict(ns=ns, value=r['value']['sum'], revision=r['revision'])


def matrix(c, args):
    values = []
    for seed, ref in base['seeds'].items():
        for (x, y), expected in zip(base['sites'], ref['outputs']):
            logic = dict(seed=int(seed), x=x, y=y)
            before = c.call('read', **args)
            if before['value'] != logic:
                c.call('write', **args, revision=before['revision'], values=logic)
            values.append(dict(input=logic, **sample(c, args, expected)))
    return values


def bench(c, args):
    # Each timing comes from an already loaded package. Rebuild the object for each cold run.
    rows = {}
    for seed, ref in base['seeds'].items():
        current = c.call('read', **args)
        c.call('write', **args, revision=current['revision'], values=dict(seed=int(seed), x=0, y=0))
        measures = {k: [] for k in ('cold_ns', 'warm_ns_per_call', 'borrow_sample_ns',
                                    'cold_mcp_ns', 'warm_mcp_ns')}
        before = resources(c, trim=True)
        for _ in range(11):
            for cold in (True, False):
                r = c.call('service.call', service='lab.diffusion.measure', input={'seed': int(seed)})['value']
                assert r['first'] == ref['outputs'][0] and r['total'] == sum(ref['outputs']) * 256
                if cold:
                    measures['cold_ns'].append(r['acquireNs'])
                    measures['warm_ns_per_call'].append(r['batchNs'] / base['sample_count'])
                else:
                    measures['borrow_sample_ns'].append(r['acquireNs'])
            assert resources(c, trim=True)['trimmed'] == 1
            for key in ('cold_mcp_ns', 'warm_mcp_ns'):
                measures[key].append(sample(c, args, ref['outputs'][0])['ns'])
            after = resources(c, trim=True)
            assert after['trimmed'] == 1
        delta = {k: after[k] - before[k] for k in ('creates', 'hits', 'requests', 'destroys')}
        assert delta == dict(creates=22, hits=22, requests=44, destroys=22), delta
        medians = {k: median(v) for k, v in measures.items()}
        rows[seed] = dict(medians=medians, trials=measures, delta=delta,
                          cold_ratio=medians['cold_ns'] / ref['median_cold_ns'],
                          warm_ratio=medians['warm_ns_per_call'] / ref['median_warm_ns'])
    return rows


def normal(c, cti):
    assert c.call('install', path=str(cti))['name'] == package
    c.call('env.create', environment=environment)
    space = c.call('open', environment=environment)['space']
    created = c.call('create', space=space, plugin=package)
    args = dict(space=space, id=created['id'])
    assert args['id'] == 1 and created['revision'] == 1
    r = dict(server=c.server['serverInfo'], before=resources(c), rssBefore=memory(c.process.pid))
    assert r['before']['requests'] == 0
    expected = base['seeds']['202607']['outputs'][0]
    r['first'] = sample(c, args, expected)
    r['cold'] = resources(c)
    assert r['cold']['creates'] == 1 and r['cold']['peakBytes'] == retained + size
    r['second'] = sample(c, args, expected)
    r['warm'] = resources(c)
    assert r['warm']['creates'] == r['warm']['hits'] == 1
    r['matrix'] = matrix(c, args)
    r['twoSeeds'] = resources(c)
    r['rssTwoSeeds'] = memory(c.process.pid)
    assert r['twoSeeds']['idle'] == r['twoSeeds']['creates'] == 2
    assert r['twoSeeds']['hits'] == 8 and r['twoSeeds']['peakBytes'] == retained * 2 + size
    # Compare ordinary observations with stats=True, which bypasses projection memoization.
    expected = base['seeds']['913']['outputs'][-1]
    sample(c, args, expected, stats=False)
    r['cached'] = resources(c)
    r['trim'] = resources(c, trim=True)
    assert r['trim']['trimmed'] == 2 and r['trim']['bytes'] == 0
    sample(c, args, expected, stats=False)
    r['afterProjection'] = resources(c)
    assert r['afterProjection']['requests'] == r['cached']['requests']
    r['rebuiltValue'] = sample(c, args, expected)
    r['rebuilt'] = resources(c)
    assert r['rebuilt']['creates'] == 3
    r['comparison'] = bench(c, args)
    r['flush'] = c.call('env.flush', space=space)
    assert not r['flush']['pending'] and r['flush']['savedRevision'] == r['flush']['revision']
    return r


def reopened(c, budget_zero=False):
    space = c.call('open', environment=environment)['space']
    args = dict(space=space, id=1)
    saved = c.call('read', **args)
    assert saved['value'] == dict(seed=913, x=137, y=128), saved
    samples = [sample(c, args, base['seeds']['913']['outputs'][-1]) for _ in range(2)]
    snap = resources(c)
    if budget_zero:
        assert snap['budgetBytes'] == snap['creates'] == snap['bytes'] == 0
        assert snap['rejected'] == 2
        temp = snap['scratch']
        assert temp['peakBytes'] == 2 * size and temp['bytes'] == 0
        assert temp['allocations'] == temp['releases'] == 4
    else:
        assert snap['creates'] == snap['hits'] == 1
    return dict(saved=saved, samples=samples, resources=snap)


def window(desktop, home, work, edit):
    prefix = 'edit' if edit else 'reopen'
    path = work / prefix
    path.mkdir()
    steps = ['id:composition/1', 'live:0.3', f'targets:{path}/before.json']
    if edit:
        steps.extend(['id:tab/cut', 'id:cut/text', 'chord:cmd+a', 'type:{"seed":913,"x":137,"y":128}',
                      'id:cut/commit', 'id:tab/stage', 'live:0.3'])
    steps.extend([f'targets:{path}/fields.json', f'snap:{path}/value.png', 'id:tab/tasks',
                  'id:runtime/resources', f'targets:{path}/usage.json', 'id:runtime/instances', 'live:0.2',
                  f'targets:{path}/instances.json', f'snap:{path}/instance.png', 'id:runtime/overview',
                  'id:runtime/trim', 'live:0.2', f'targets:{path}/after.json'])
    cmd = [desktop, '--studio', '--environment', environment, '--silent',
           f'--nanoui-snapshot={path}/trim.png', '--nanoui-script=' + ';'.join(steps)]
    if not edit:
        cmd.append('--nanoui-dark')
    p = subprocess.run(cmd, env=dict(os.environ, CUTRANS_HOME=str(home)), cwd=path,
                       capture_output=True, text=True, timeout=90)
    assert p.returncode == 0, (p.stdout[-500:], p.stderr[-500:])
    data = json.loads(p.stdout)
    assert data['id'] == 1 and not data['message'] and not data['layoutIssue'], data
    assert data['services']['gui']['calls'] > 0

    def targets(group):
        return {e['id']: e for e in json.loads((path / (group + '.json')).read_text())}

    def fields(group):
        return {key[6:]: int(t['value']) for key, t in targets(group).items() if key.startswith('field/')}

    before = fields('before')
    after = fields('fields')
    assert before == (dict(seed=913, x=0, y=0) if edit else after), before
    assert after == dict(seed=913, x=137, y=128)
    usage = targets('usage')['runtime/usage']['value']
    instance = targets('instances')['runtime/instance/0']
    trim = targets('after')
    assert '128.0KiB' in usage and package in instance['label'] and '共享' in instance['value']
    assert '实例 0B' in trim['runtime/usage']['value'] and '1 个实例' in trim['runtime/result']['label']
    shots = {}
    for name in ('value', 'instance', 'trim') if edit else ('value',):
        dest = proof / (prefix + '-' + name + '.png')
        shutil.copyfile(path / (name + '.png'), dest)
        shots[dest.name] = sha(dest)
    return dict(id=data['id'], revision=data['revision'], services=data['services'], fieldsBefore=before,
                fieldsAfter=after, usage=usage, instance=instance['label'], detail=instance['value'],
                trim=trim['runtime/result']['label'], afterTrim=trim['runtime/usage']['value'], screenshots=shots)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--release', type=Path, required=True)
    d = parser.parse_args().release.resolve()
    sdk = d / 'SDK'
    host = d / 'Cutrans 0.49.app/Contents/MacOS/cutrans-headless'
    desktop = host.with_name('cutrans')
    for exe in (host, desktop):
        subprocess.run(['codesign', '--verify', '--strict', exe], check=True)
    report = dict(host=sha(host), desktop=sha(desktop), codesign='verified --strict',
                  baseline=sha(base_path), sources=base['sources'], kernelLinesChanged=0)
    files = ('field.zig', 'standalone.zig', 'freeze.py', 'plugin.zig', 'plugin.json', 'verify.py')
    report['lineCounts'] = {f: len((here / f).read_text().splitlines()) for f in files}
    report['adapterLines'] = (here / 'plugin.zig').read_text().split('// Diagnostic service')[0].count('\n')
    report['instrumentationLines'] = report['lineCounts']['plugin.zig'] - report['adapterLines']
    sys.path.insert(0, str(sdk))
    from client import Client, install_services
    os.environ.pop('CUTRANS_INSTANCE_BYTES', None)
    with tempfile.TemporaryDirectory(dir=scratch) as folder:
        work = Path(folder)
        home = work / 'user'
        cti = work / (package + '.cti')
        subprocess.run([sys.executable, '-B', sdk / 'pack.py', here, cti], check=True, cwd=work)
        report['cti'] = sha(cti)
        report['installed'] = install_services(host, home, d / 'Plugins', services=['gui', 'mcp'])
        with Client(host, home=home, mode='isolated') as c:
            mcp = normal(c, cti)
        report['comparison'] = mcp.pop('comparison')
        report['mcp'] = mcp
        print('MCP', {s: r['medians'] for s, r in report['comparison'].items()})
        gui = report['gui'] = dict(edit=window(desktop, home, work, True),
                                   reopen=window(desktop, home, work, False))
        assert gui['edit']['revision'] == gui['reopen']['revision'] == mcp['flush']['revision'] + 1
        for key in ('reopen', 'zeroBudget'):
            client = Client(host, home=home, mode='isolated')
            if key == 'zeroBudget':
                client.env['CUTRANS_INSTANCE_BYTES'] = '0'
            with client as c:
                mcp[key] = reopened(c, key == 'zeroBudget')
            assert mcp[key]['saved']['revision'] == gui['edit']['revision']
    assert sha(host) == report['host'] and sha(desktop) == report['desktop']
    assert sha(here / 'field.zig') == base['sources']['field.zig']
    report['ok'] = True
    (proof / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    print('PASS', proof / 'report.json')


if __name__ == '__main__':
    main()
