"""Compare independent releases with identical MCP requests and the same artwork.
Each child uses its own SDK and empty user. No existing environment is opened.
"""
import argparse
import base64
import hashlib
import json
import math
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import install_packages, prepare_services


def row(key, **fields):
    return {"$id": key, **fields}


def layer(key, color, x, y, size):
    dot = row(key+'dot', color=color, size=size, points=[dict(x=x, y=y)])
    return row(key, name=key, strokes=[dot])


def summary(values):
    return dict(count=len(values), medianMs=round(statistics.median(values), 4),
                p90Ms=round(sorted(values)[math.ceil(len(values) * .9)-1], 4))


def measure(release, work, n, trial):
    sys.path.insert(0, str(release / 'SDK'))
    from client import Client
    app, = release.glob('*.app')
    host = app / 'Contents/MacOS/cutrans-headless'
    home = work / 'profile'
    prepare_services(host, home)
    client = Client(host, home=home, mode='isolated')
    client.env.update(HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work)+'/',
                      CUTRANS_PROJECTION_STATS='1')
    results = dict(timings={}, digests={}, build=release.name, trial=trial,
                   host=hashlib.sha256(host.read_bytes()).hexdigest())
    with client as c:
        tools = {t['name'] for t in c.tools()}
        now = 'transaction' in tools
        required = ['ct.canvas','ct.canvas.image','ct.rig','ct.edit']
        if now:
            required.append('ct.layers.adjust')
        install_packages(c, release/'Plugins', *required)
        s = c.call('blank')['space']

        def call(op, **kw):
            return c.call(op, space=s, **kw)

        def make(name, **values):
            return call('create', plugin=name, values=values)['id']

        def sample(name, fn):
            ts = []
            for i in range(n+3):
                begin = time.perf_counter_ns()
                value = fn(i)
                ms = (time.perf_counter_ns()-begin)/1e6
                if i >= 3:
                    ts.append(ms)
            results['timings'][name] = ts
            return value

        def pixels(i, t=None):
            req = dict(width=160, height=90)
            if t is not None:
                req.update(t=t, signal='image')
            r = call('observe', id=i, request=req, delivery=dict(encoding='rgba'))
            data = base64.b64decode(r['rgba'], validate=True)
            if r.get('frame'):
                call('frame.release', frame=r['frame'])
            assert len(data) == 160*90*4
            return data

        def capture(stage):
            pair = [pixels(film, t) for t in (3, 36)]
            results['digests'][stage] = [hashlib.sha256(p).hexdigest() for p in pair]
            return pair

        def setval(i, path, value, op='replace'):
            return call('patch', id=i, patches=[dict(op=op,path=path,value=value)])

        # Same graph on each release, before we construct either local effect.
        # Measure both a change away from the member bindings and one within them.
        source = make('ct.canvas', layers=[row('k'+str(i),name='相同') for i in range(128)])
        rig = make('ct.rig', source=source,
                   parts=[row('p'+str(i),layer='k'+str(i),name='重复') for i in range(128)])
        untouched = make('ct.canvas',layers=[layer('a','#3366CC',.5,.5,.05)])
        sample('other-128',lambda i: setval(untouched,'/layers/@a/name',str(i)))
        sample('patch-128',lambda i: setval(rig,'/parts/@p70/px',.3+.4*(i%2)))
        assert call('read',id=rig,path='/parts/@p70/layer')['value']=='k70'
        call('close')
        s = c.call('blank')['space']
        art = make('ct.canvas',layers=[layer('iris','#884422',.5,.5,.60),
                                       layer('glint','#ffffff',.5625,.4,.1)])
        still = make('ct.canvas.image', source=art)
        film = make('ct.edit',duration=40,tracks=[row('film',clips=[
            row('opening',start=2,duration=2,source=still),
            row('close',start=35.5,duration=2,source=still)])])
        sample('read-field', lambda _: call('read',id=still,path='/source'))
        sample('observe-release', lambda _: pixels(film,36))
        first, second = capture('before')
        assert first == second
        path = '/tracks/@film/clips/@close/source'
        rev = call('read',id=film)['revision']
        start = time.perf_counter_ns()
        if now:
            steps = [{'op':'create','as':'shift','plugin':'ct.layers.adjust','values':dict(
                        source=art,adjustments=[dict(layer='glint',x=-2)])},
                     {'op':'copy','as':'image','from':still},
                     {'op':'rebind','id':'image','path':'/source','from':art,'to':'shift'},
                     {'op':'rebind','id':film,'path':path,'from':still,'to':'image'}]
            reply = call('transaction',revision=rev,steps=steps)
            effect = reply['ids']['shift']
        else:
            other = call('create',plugin='ct.canvas.image',revision=rev,
                         rebind=dict(id=film,path=path,**{'from':still}))['id']
            effect = make('ct.rig',source=art)
            call('action',id=effect,name='parts',args={})
            parts = call('read',id=effect)['value']['parts']
            target = next(x['$id'] for x in parts if x['name']=='glint')
            setval(effect,'/controls',[dict(name='shift',value=1)])
            control = call('read',id=effect)['value']['controls'][0]['$id']
            setval(effect,'/poses',[dict(part=target,control=control,x=-2/160)])
            setval(other,'/source',effect)
        results['setupMs'] = (time.perf_counter_ns()-start)/1e6
        results['revisions'] = call('read',id=film)['revision'] - rev
        assert results['revisions'] == (1 if now else 6)
        def white(p):
            xs = [i%160 for i in range(160*90) if p[i*4:i*4+4] == b'\xff'*4]
            return sum(xs)/len(xs)
        assert [white(p) for p in capture('offset')] == [89.5,87.5]
        color = '/layers/@iris/strokes/@irisdot/color'
        sample('patch-upstream',lambda i: setval(art,color,['#3366CC','#884422'][i%2]))
        setval(art,color,'#3366CC')
        def rgb(p, x):
            start = 4*(160*45+x)
            return p[start:start+3].hex()
        assert [rgb(p,80) for p in capture('recolored')] == ['3366cc']*2
        setval(art,'/layers/1',layer('spot','#ff8855',.425,.5,.07),'add')
        results['inserted'] = [rgb(p,68) for p in capture('inserted')]
        assert results['inserted'] == (['ff8855']*2 if now else ['ff8855','3366cc'])
        # Hundreds of other layers must not require a copy or an extra render.
        dense = make('ct.canvas',layers=[row('k'+str(i),name='相同') for i in range(256)])
        def lookup(i):
            out = call('catalog',id=i,collection='layers',query={'keys':['k220','k0']})
            assert [it['$id'] for it in out['items']] == ['k0','k220']
            return out['items']
        direct = sample('catalog-direct', lambda _: lookup(dense))
        if now:
            for depth in range(1,9):
                dense = make('ct.layers.adjust',source=dense)
                if depth in (1,4,8):
                    assert sample('catalog-depth-'+str(depth),lambda _: lookup(dense)) == direct
                assert 'layers' not in call('read',id=dense)['value']
    return results


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--release', type=Path, required=True)
    p.add_argument('--baseline', type=Path)
    p.add_argument('--rounds', type=int, default=21)
    p.add_argument('--trial', type=int, default=0)
    args = p.parse_args()
    proof = Path(os.environ['CUTRANS_PROOF_DIR'])
    if not args.baseline:
        with tempfile.TemporaryDirectory(dir=os.environ['CUTRANS_SCRATCH_DIR']) as tmp:
            r = measure(args.release.resolve(),Path(tmp),args.rounds,args.trial)
        (proof/('forwarding-%s.json'%args.trial)).write_text(json.dumps(r,ensure_ascii=False,indent=2)+'\n')
        print(r['build'],r['inserted'],{k:summary(t) for k,t in r['timings'].items()},flush=True)
        return
    order = [args.baseline,args.release,args.release,args.baseline,args.baseline,args.release]
    report = {}
    outputs = {}
    for i,d in enumerate(order):
        subprocess.run([sys.executable,'-B',__file__,'--release',str(d),'--trial',str(i),
                        '--rounds',str(args.rounds)],check=True)
        rec = json.loads((proof/('forwarding-%s.json'%i)).read_bytes())
        # Both 0.47 and 0.48 implement live member forwarding. The older
        # comparison fixture used a one-off copy, so its last frame differs.
        stages = ['before','offset','recolored']
        if rec['revisions']==1:
            stages.append('inserted')
        for k in stages:
            assert outputs.setdefault(k,rec['digests'][k]) == rec['digests'][k]
        r = report.setdefault(rec['build'],dict(values={},setup=[],revisions=rec['revisions'],inserted=rec['inserted']))
        for k,values in rec['timings'].items():
            r['values'].setdefault(k,[]).extend(values)
        r['setup'].append(rec['setupMs'])
    for r in report.values():
        r['values'] = {k:summary(v) for k,v in r['values'].items()}
        r['setup'] = summary(r['setup'])
    (proof/'paired.json').write_text(json.dumps(dict(runs=report,hashes=outputs),ensure_ascii=False,indent=2)+'\n')


if __name__ == '__main__':
    main()
