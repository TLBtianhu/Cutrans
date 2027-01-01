"""Alternate the frozen executable and the stock plugin in fresh macOS processes."""
import argparse
import ctypes
import json
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
import tempfile
import time

from freeze import here, proof, scratch, sha
from verify import base, base_path, bench, environment, matrix, package, resources


def cpu_reader():
    # macOS HOST_CPU_LOAD_INFO gives aggregate CPU ticks in user, system, idle and nice.
    lib = ctypes.CDLL(None)
    host = lib.mach_host_self()

    def read():
        ticks = (ctypes.c_uint32 * 4)()
        count = ctypes.c_uint32(4)
        result = lib.host_statistics(host, 3, ticks, ctypes.byref(count))
        if result or count.value != 4:
            raise RuntimeError('Unable to read macOS CPU ticks')
        return list(ticks)

    return read


def busy_percent(before, after):
    changes = [(b - a) % 2**32 for a, b in zip(before, after)]
    return round(100 * (1 - changes[2] / sum(changes)), 2) if sum(changes) else None


def native(exe):
    rows = {s: dict(trials=dict(cold_ns=[], warm_ns_per_call=[])) for s in base['seeds']}
    with subprocess.Popen([exe], cwd=exe.parent, stderr=subprocess.PIPE, text=True) as proc:
        _, output = proc.communicate()
        assert proc.returncode == 0
    for line in output.splitlines():
        seed, trial, cold, warm, first, *values, total = map(int, line.split())
        row = rows[str(seed)]
        assert values == base['seeds'][str(seed)]['outputs']
        assert first == values[0] and total == sum(values) * 256
        assert trial == len(row['trials']['cold_ns'])
        row['trials']['cold_ns'].append(cold)
        row['trials']['warm_ns_per_call'].append(warm / base['sample_count'])
    for row in rows.values():
        assert len(row['trials']['cold_ns']) == 11
        row['medians'] = {key: median(values) for key, values in row['trials'].items()}
    return dict(pid=proc.pid, seeds=rows)


def plugin(host, home):
    from client import Client
    with Client(host, home=home, mode='isolated') as c:
        pid = c.process.pid
        args = dict(space=c.call('open', environment=environment)['space'], id=1)
        assert resources(c)['requests'] == 0
        # Load code and check each input separately from measured calls.
        values = matrix(c, args)
        rows = bench(c, args)
        for row in rows.values():
            # Recompute ratios against this pair, not the original run.
            del row['cold_ratio'], row['warm_ratio']
        assert resources(c)['idle'] == 0
        flushed = c.call('env.flush', space=args['space'])
        assert not flushed['pending'] and not flushed['error']
    assert c.process is None
    return dict(pid=pid, seeds=rows, sums=[v['value'] for v in values])


def summary(pairs):
    rows = {}
    for seed in base['seeds']:
        def values(which, name):
            return [pair[which]['seeds'][seed]['medians'][name] for pair in pairs]

        def aggregate(which):
            names = pairs[0][which]['seeds'][seed]['medians']
            return {name: median(values(which, name)) for name in names}

        metrics = {}
        for key in ('cold_ns', 'warm_ns_per_call'):
            ratios = [p / n for p, n in zip(values('plugin', key), values('native', key))]
            metrics[key] = dict(median=median(ratios), by_pair=ratios,
                                native_first=median(ratios[0::2]), plugin_first=median(ratios[1::2]))
        rows[seed] = dict(native=aggregate('native'), plugin=aggregate('plugin'), ratios=metrics)
    return rows


def run(d, count):
    assert count >= 4 and count % 2 == 0
    sdk = d / 'SDK'
    host = d / 'Cutrans 0.46.app/Contents/MacOS/cutrans-headless'
    report = proof / 'report.json'
    original = json.loads(report.read_text())
    files = [base_path, report, host] + [here / name for name in original['lineCounts']]
    digests = {p.name: sha(p) for p in files}
    assert original['ok'] and original['baseline'] == sha(base_path) and original['host'] == sha(host)
    subprocess.run(['codesign', '--verify', '--strict', host], check=True)
    sys.path.insert(0, str(sdk))
    from client import Client, install_services
    os.environ.pop('CUTRANS_INSTANCE_BYTES', None)
    read_cpu = cpu_reader()
    pairs = []
    with tempfile.TemporaryDirectory(dir=scratch) as temp:
        work = Path(temp)
        home, exe, cti = work / 'user', work / 'standalone', work / (package + '.cti')
        assert subprocess.check_output(['zig', 'version'], text=True).strip() == base['zig']
        subprocess.run([*base['command'], '-femit-bin=' + str(exe)], cwd=here, check=True)
        subprocess.run([sys.executable, '-B', sdk / 'pack.py', here, cti], cwd=work, check=True)
        assert sha(cti) == original['cti']
        binary = sha(exe)
        installed = install_services(host, home, d / 'Plugins', services=['gui', 'mcp'])
        assert installed == original['installed']
        with Client(host, home=home, mode='isolated') as c:
            assert c.call('install', path=str(cti))['name'] == package
            c.call('env.create', environment=environment)
            space = c.call('open', environment=environment)['space']
            assert c.call('create', space=space, plugin=package)['id'] == 1
            assert not c.call('env.flush', space=space)['pending']

        # Untimed primer in separate processes. Keep all compilation outside the pairs.
        native(exe)
        plugin(host, home)
        time.sleep(0.5)
        begin = read_cpu()
        time_ns = time.time_ns()
        for i in range(count):
            order = ['native', 'plugin'] if i % 2 == 0 else ['plugin', 'native']
            pair = dict(order=order)
            for which in order:
                tick = read_cpu()
                start = time.perf_counter_ns()
                result = native(exe) if which == 'native' else plugin(host, home)
                pair[which] = dict(**result, process_elapsed_ns=time.perf_counter_ns() - start,
                                   machine_busy_pct=busy_percent(tick, read_cpu()))
            pairs.append(pair)
        elapsed = time.time_ns() - time_ns
        busy = busy_percent(begin, read_cpu())
    assert len({row[k]['pid'] for row in pairs for k in row['order']}) == count * 2
    assert digests == {p.name: sha(p) for p in files}
    return dict(ok=True, host=sha(host), baseline=sha(base_path), report=sha(report), hashes=digests,
                cti=original['cti'], standalone=binary, same_binary_as_baseline=binary == base['binary'],
                script=sha(Path(__file__)), pairCount=count, trialsPerSeed=11, samplesPerBatch=1024,
                inputs=base['sites'], expected={s: r['outputs'] for s, r in base['seeds'].items()},
                beganUnixNs=time_ns, elapsedNs=elapsed, logicalCpus=os.cpu_count(), machine_busy_pct=busy,
                method=dict(cold_ns='Build object and sample one site. Plugin includes lease acquisition.',
                            warm_ns_per_call='One 1024-site batch on an existing map, excluding lease.',
                            borrow_sample_ns='Plugin cache hit plus one sample, excluding release.',
                            mcp_ns='Per observe round trip with stats=true. Cold rebuilds, warm reuses.',
                            ratios='Median of paired plugin/native ratios. No measurements filtered.',
                            machine_busy_pct='All CPU ticks except idle over all CPU ticks, including tests.'),
                summary=summary(pairs), pairs=pairs)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--release', type=Path, required=True)
    parser.add_argument('--pairs', type=int, default=8)
    args = parser.parse_args()
    dest = proof / 'paired.json'
    assert not dest.exists(), dest
    result = run(args.release.resolve(), args.pairs)
    with dest.open('x') as stream:
        json.dump(result, stream, indent=2)
    print(dest, result['machine_busy_pct'], json.dumps(result['summary']))
