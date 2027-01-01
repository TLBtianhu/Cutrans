"""File jobs and retained assets must remain separate across five producers.

Run inside tools/dev_task.py.  Large output and private profiles live in scratch.
The report contains sizes, timings and hashes only.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
from service_fixture import install_packages, prepare_services
from delivery.signal_av import assets
from resources.prepare import scene_values


def digest(file):
    h = hashlib.sha256()
    with file.open('rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def snapshot(folder):
    return {p.relative_to(folder).as_posix(): digest(p)
            for p in folder.rglob('*') if p.is_file()}


def streams(file):
    result = subprocess.check_output(['ffprobe', '-v', 'error', '-show_entries',
                                      'stream=codec_type,codec_name,duration,channels,width,height',
                                      '-of', 'json', file])
    return json.loads(result)['streams']


def run(release, work, large):
    sys.path.insert(0, str(release / 'SDK'))
    from client import Client, ToolError
    app, = release.glob('*.app')
    host = app / 'Contents/MacOS/cutrans-headless'
    home = work / 'test-profile'
    folder = home / 'Environments' / '文件交付'
    out = work / 'exports'
    out.mkdir()
    report = {}
    prepare_services(host, home)
    with Client(host, home=home, mode='isolated') as c:
        install_packages(c, release / 'Plugins', 'ct.edit', 'ct.decode.image', 'ct.decode.audio',
                         'ct.mixer', 'ct.subtitle', 'ct.score.sheet', 'ct.space')
        c.call('env.create', environment=folder.name)
        s = c.call('open', environment=folder.name)['space']

        def call(op, **opts):
            return c.call(op, space=s, **opts)

        def make(plugin, **values):
            return call('create', plugin=plugin, values=values)['id']

        def rss_kib():
            return int(subprocess.check_output(['ps', '-p', str(c.process.pid), '-o', 'rss=']))

        def wait(job, samples=None):
            deadline = time.monotonic() + 180
            while time.monotonic() < deadline:
                status = call('job.status', job=job)
                if samples is not None:
                    samples.append(rss_kib())
                if status['status'] not in ('queued', 'running'):
                    return status
                time.sleep(.02)
            raise TimeoutError(job)

        def start(task, target=None):
            i, name, args = task
            opts = {} if target is None else {'output': str(target)}
            return call('job.start', id=i, name=name, args=args, **opts)['job']

        def refuse(op, **opts):
            try:
                call(op, **opts)
            except ToolError as e:
                return e.payload['err']
            raise AssertionError('unexpected success ' + op)

        def export(task, label):
            rev = call('env.flush')['revision']
            before = snapshot(folder)
            target = out / label
            samples = [rss_kib()] if label in ('long-video', 'wide-stems') else None
            t = time.monotonic()
            job = start(task, target)
            result = wait(job, samples)
            elapsed = time.monotonic() - t
            assert result['status'] == 'exported' and result['baseRevision'] == rev, result
            assert result['output'] == str(target) and result['stagedCount'] == 0, result
            files = [target / f['name'] for f in result['files']]
            assert files and set(target.iterdir()) == set(files)
            assert all(f.stat().st_size == r['bytes'] > 0 for f, r in zip(files, result['files']))
            row = report[label] = dict(seconds=elapsed, files=result['files'], revision=rev,
                                       sha256=[digest(f) for f in files], commitError=refuse('job.commit', job=job))
            if samples:
                row.update(rssStartKiB=samples[0], sampledPeakKiB=max(samples), samples=len(samples))
            call('job.discard', job=job)
            assert call('env.flush')['revision'] == rev and before == snapshot(folder)
            assert [digest(f) for f in files] == row['sha256']
            print(label, [f.stat().st_size for f in files], 'bytes', round(elapsed, 3), 's', flush=True)
            return files

        still, sound = (call('asset.import', path=str(p))['id'] for p in assets(work))
        img = make('ct.decode.image', asset=still)
        wav = make('ct.decode.audio', asset=sound)
        movie = make('ct.edit', duration=.36, tracks=[dict(clips=[dict(source=img, duration=.36)]),
                                                     dict(clips=[dict(source=wav, duration=.36)])])
        mix = make('ct.mixer', tracks=[dict(name='轨一', source=wav), dict(name='轨二', source=wav)])
        cases = {
            'MOV': (movie, 'export', dict(width=64, height=32, fps=24, title='取样.mov')),
            'WAV': (mix, 'stems', dict(duration=.25, rate=48000)),
            'SRT': (make('ct.subtitle', cues=[dict(start=0, end=1, text='测试')]), 'exportSRT', {}),
            'GLB': (make('ct.space', **scene_values()), 'exportGLB', dict(t=0)),
            'MIDI': (make('ct.score.sheet', notes=[dict(beat=0, pitch=60, duration=1)]),
                     'exportMidi', dict(format=1, ppq=960)),
        }
        for label, task in cases.items():
            files = export(task, label)
            if label == 'MOV':
                assert {x['codec_type'] for x in streams(files[0])} == {'video', 'audio'}
            elif label == 'WAV':
                assert len(files) == 2 and all(streams(f)[0]['codec_type'] == 'audio' for f in files)
            elif label == 'SRT':
                assert '测试' in files[0].read_text()
            else:
                assert files[0].read_bytes()[:4] == {'GLB': b'glTF', 'MIDI': b'MThd'}[label]
            # Same input, this time explicitly create environment assets.
            job = start(task)
            status = wait(job)
            assert status['status'] == 'ready', status
            result = call('job.commit', job=job)
            assert result['revision'] == report[label]['revision'] + 1
            ids = result['createdAssets']
            assert len(ids) == len(files)
            for aid, f in zip(ids, files):
                retained = work / ('retained-' + f.name)
                call('asset.export', id=aid, path=str(retained))
                assert digest(f) == digest(retained), (label, f.stat().st_size, retained.stat().st_size)
            report[label]['assetCount'] = len(ids)

        protected = snapshot(out)
        try:
            denied = wait(start(cases['MOV'], out / 'MOV'))
            assert denied['status'] == 'failed', denied
        except ToolError as e:
            report['duplicate'] = e.payload['err']
        assert protected == snapshot(out)
        long = (make('ct.edit', duration=2800, tracks=[]), 'export', dict(width=16, height=16, fps=1))
        rev = call('env.flush')['revision']
        before = snapshot(folder)
        job = start(long, out / 'cancel')
        call('job.cancel', job=job)
        end = wait(job)
        assert end['status'] == 'cancelled' and not (out / 'cancel').exists(), end
        deadline = time.monotonic() + 10
        while any(out.glob('.cutrans-output-*')) and time.monotonic() < deadline:
            time.sleep(.02)
        assert not any(out.glob('.cutrans-output-*'))
        assert snapshot(out) == protected and call('env.flush')['revision'] == rev and snapshot(folder) == before
        report['cancelled'] = True
        if large:
            mov, = export(long, 'long-video')
            assert mov.stat().st_size > 512 << 20
            info = report['long-video']['streams'] = streams(mov)
            assert len(info) == 2 and all(abs(float(v['duration']) - 2800) < .001 for v in info), info
            wide = make('ct.mixer', channels=128, tracks=[dict(name=title, source=wav)
                                                         for title in ('左', '右')])
            files = export((wide, 'stems', dict(duration=6, rate=48000)), 'wide-stems')
            assert sum(f.stat().st_size for f in files) > 256 << 20
            for f in files:
                item, = streams(f)
                assert item['channels'] == 128 and abs(float(item['duration'])-6) < .001
        call('env.flush')
        saved = snapshot(folder)
        call('close')
    with Client(host, home=home, mode='isolated') as c:
        s = c.call('open', environment=folder.name)['space']
        call('env.flush')
        assert saved == snapshot(folder)
        report['reopened'] = True
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--release', required=True, type=Path)
    parser.add_argument('--large', action='store_true')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=os.environ['CUTRANS_SCRATCH_DIR']) as tmp:
        data = run(args.release.resolve(), Path(tmp), args.large)
    (Path(os.environ['CUTRANS_PROOF_DIR']) / 'output-files.json').write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + '\n')
