"""Account one dense drawing while measuring repeated retained-frame reads.

Run with --release DIR from dev_task. The calls are identical for both
executables, including delivery and pixel verification. No encoded PNG.
"""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import statistics
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from delivery.target_scope import ReplyMeter


def measure(release, work, rounds):
    sys.path.insert(0, str(release / 'SDK'))
    from client import Client, install_services
    host = release / 'Cutrans 0.49.app/Contents/MacOS/cutrans-headless'
    home, plugins = work / 'user', release / 'Plugins'
    env = dict(os.environ, HOME=str(work), TMPDIR=str(work) + '/', CFFIXED_USER_HOME=str(work),
               CUTRANS_HOME=str(home), CUTRANS_PROVIDERS='{}')
    env.pop('CUTRANS_RUNTIME', None)
    install_services(host, home, plugins, env=env)
    conn = Client(host, mode='isolated', home=home)
    conn.env = env
    report = dict(host=hashlib.sha256(host.read_bytes()).hexdigest(), packages={}, rounds=rounds)
    with conn as c:
        meter = ReplyMeter(c.process.stdout)
        c.process.stdout = meter
        for name in ('ct.timeline', 'ct.media', 'ct.mlx', 'ct.speech.asr', 'ct.subtitle', 'ct.subtitle.editor'):
            package = plugins / (name + '.cti')
            assert c.call('install', path=str(package))['name'] == name
            report['packages'][name] = hashlib.sha256(package.read_bytes()).hexdigest()
        space = c.call('blank')['space']
        cues = [{'$id': f'k{i}', 'text': '相同', 'start': i*.002, 'end': (i+.875)*.002}
                for i in range(2048)]
        suggestions = [dict({'$id': format(i, '024x')}, cue=r['$id'], text=r['text'],
                            start=r['start'], end=r['end'], oldStart=r['start'], oldEnd=r['end'])
                       for i, r in enumerate(cues)]
        cid = c.call('create', space=space, plugin='ct.subtitle',
                     values=dict(cues=cues, suggestions=suggestions))['id']
        scope = dict(space=space, observer='review', viewId='track', id=cid, editor='ct.subtitle.editor/main')
        c.call('view', **scope, settings=dict(range=dict(first=0, span=6)))
        def status():
            s = c.call('frame.stats', space=space)
            assert s['chargedBytes'] == s['pixelBytes'] + s['metadataBytes']
            return {k: s[k] for k in ('chargedBytes', 'metadataBytes', 'pixelBytes', 'blocks',
                                       'frames', 'borrows', 'budgetBytes')}
        def release_id(r):
            assert c.call('frame.release', space=space, frame=r['frame'])['released']
        def trial(label, op, **args):
            times = []
            for i in range(rounds + 2):
                start = time.perf_counter_ns()
                r = c.call(op, **args)
                elapsed = time.perf_counter_ns() - start
                if i >= 2:
                    times.append(elapsed)
                if i < rounds + 1 and op != 'frame.point':
                    release_id(r)
            report[label] = dict(ns=times, medianMs=round(statistics.median(times)/1e6, 4),
                                 bytes=meter.bytes, returned=len(r['targets']))
            return r
        source = trial('observe', 'observe', **scope, request=dict(t=2.0488, width=1000, height=500),
                       delivery=dict(encoding='none'))
        report['source'] = before = status()
        crop = trial('crop', 'frame.get', space=space, frame=source['frame'],
                     delivery=dict(encoding='none', crop=dict(x=400, y=0, width=100, height=500)))
        report['derivative'] = after = status()
        assert before['frames'] == 1 and after['frames'] == 2
        for key in ('metadataBytes', 'pixelBytes', 'chargedBytes', 'blocks'):
            assert before[key] == after[key]
        hit = trial('point', 'frame.point', space=space, frame=crop['frame'], x=12, y=390)
        assert (hit['x'], hit['y']) == (412, 390) and hit['targets'] and status() == after
        assert any(t['x'] <= 412 < t['x'] + t['w'] and t['y'] <= 390 < t['y'] + t['h']
                   for t in hit['targets'])
        release_id(source)
        rgba = c.call('frame.get', space=space, frame=crop['frame'], delivery=dict(encoding='rgba'))
        image = base64.b64decode(rgba['rgba'], validate=True)
        assert len(image) == 2_000_000
        report['image'] = hashlib.sha256(image).hexdigest()
        for r in (crop, rgba):
            release_id(r)
        report['final'] = status()
        assert report['final']['frames'] == report['final']['chargedBytes'] == 0
        return report


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--release', type=Path, required=True)
    p.add_argument('--rounds', type=int, choices=range(3, 51), default=11)
    args = p.parse_args()
    d = args.release.resolve()
    with tempfile.TemporaryDirectory(dir=os.environ['CUTRANS_SCRATCH_DIR']) as tmp:
        result = measure(d, Path(tmp), args.rounds)
    path = Path(os.environ['CUTRANS_PROOF_DIR']) / ('cost-' + result['host'][:8] + '.json')
    path.write_text(json.dumps(result, indent=2) + '\n')
    print(d.name, result['source'], {k: result[k]['medianMs'] for k in ('observe','crop','point')})
