"""Run against a frozen build. Pass its SDK directory as the only argument."""
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sdk = Path(sys.argv[1]).resolve()
here = Path(__file__).resolve().parent
proof = Path(os.environ['CUTRANS_PROOF_DIR'])
bin_dir = sdk.parent / 'Cutrans 0.46.app/Contents/MacOS'
sys.path.insert(0, str(sdk))
from client import install_services, Client, ToolError


def main(root):
    os.environ.update(CUTRANS_HOME=str(root/'home'), TMPDIR=str(root))
    install_services(bin_dir / 'cutrans-headless', root / 'home', sdk.parent / "Plugins")
    with Client(bin_dir/'cutrans-headless', home=root/'home', mode='isolated') as c:
        for name in ('field.meter', 'field.sampler'):
            pkg = root / (name+'.cti')
            libs = ['--lib', here/'field.meter'] if name == 'field.sampler' else []
            subprocess.run([sys.executable, '-B', sdk/'pack.py', here/name, pkg, *libs], check=True)
            c.call('install', path=str(pkg))
        c.call('env.create', environment='河口采样')
        space = c.call('open', environment='河口采样')['space']

        def call(op, **args):
            return c.call(op, space=space, **args)

        def create(plugin, title, **values):
            return call('create', plugin=plugin, title=title, values=values)['id']

        meter = create('field.meter', '电导率原始记录')
        inner = create('field.sampler', '分样泵', source=meter, offset=5, ramp=1, hold=2)
        outer = create('field.sampler', '取水泵', source=inner)
        slot = dict(observer='station', viewId='A')
        rev = call('state')['revision']
        report = {'samples':[], 'gui':[]}

        def locate(id, t, **args):
            r = call('locate', id=id, path='/source', request=dict(position=dict(t=t), **args))
            assert r['mode']=='custom' and r['revision']==rev
            return r['positions']

        def enter(id, t=None):
            request = {} if t is None else {"position":{"t":t}}
            return call('nav.enter', **slot, id=id, path='/source', revision=rev, request=request)

        def back(t=None):
            request = {} if t is None else {"position":{"t":t}}
            return call('nav.back', **slot, request=dict(sync=True, **request))

        for wall, split, raw, reading in [
            (0, 2, 5.5, 510),
            (2, 2.5, 5.5, 510),
            (3, 3.125, 6.625, 491.875),
            (4, 4, 7.5, 415),
            (6.999, 4, 7.5, 415),
            (7, 5, 8.5, 320.5),
            (8, 6, 9.5, 270.5),
            (99, 97, 100.5, 236)
        ]:
            r = call('observe', id=outer, stats=True, request={'t':wall})
            actual = [[s['id'], s['request']['t']] for s in reversed(r['stats']['samples'])]
            assert r['stats']['renders']==3 and actual==[[outer,wall],[inner,split],[meter,raw]]
            assert r['value']==dict(recordSeconds=raw, microSiemensPerCm=reading), r
            assert locate(outer,wall)==[dict(position={'t':split})] and locate(inner,split)==[dict(position={'t':raw})]
            for result, target, t, depth in (
                (enter(outer,t=wall), inner,split,1), (enter(inner), meter,raw,2),
                (back(), inner,split,1), (back(), outer,wall,0)
            ):
                assert result['id']==target and math.isclose(result['position']['t'],t) and result['depth']==depth, result
            report['samples'].append(dict(actual=actual, value=r['value'], roundTrip=True))

        assert locate(inner,0.5)==[dict(position={'t':5.125})]
        assert locate(inner,5.125,reverse=True)==[dict(position={'t':0.5})]
        assert locate(inner,5.5,reverse=True)==[dict(position={'t':1,'until':3}, confirm=True)]
        assert locate(outer,4,reverse=True)==[dict(position={'t':4,'until':7}, confirm=True)]
        # A valid parent anchor selects an exact occurrence. The right
        # endpoint belongs to the next run and must not silently rewind.
        for anchor in (4, 5.125, math.nextafter(7, 4)):
            assert locate(outer,4,reverse=True,anchor=dict(t=anchor))==[dict(position=dict(t=anchor))]
        assert locate(outer,4,reverse=True,anchor=dict(t=7))==[dict(position=dict(t=4,until=7), confirm=True)]
        enter(outer,t=7)
        before = call('nav.state', **slot)
        pending = back(t=4)
        assert pending['ambiguous'] and pending['positions'] == locate(outer,4,reverse=True)
        assert before == call('nav.state', **slot)
        selected = call('nav.back', **slot, revision=pending['revision'],
                        request=dict(sync=True, position=dict(t=4), choice=0))
        assert selected['depth']==0 and selected['position']['t']==4
        assert locate(outer,4.5,reverse=True)==[]
        assert locate(outer,1.999,reverse=True)==[]
        assert locate(outer,5,reverse=True)==[dict(position={'t':7})]
        assert locate(outer,2,branch='absent')==[]
        enter(outer,t=2)
        enter(inner)
        try:
            back(t=6)
        except ToolError as err:
            assert err.payload['err']=='NoLocation', err
            report['purgeError'] = err.payload['err']
        else:
            raise AssertionError('discarded flush unexpectedly found')
        assert call('nav.state', **slot)['depth']==2
        assert back(t=8.5)['position']['t']==5 and back()['position']['t']==7
        report['movedBack']=[8.5,5,7]
        status = call('env.flush')
        assert status['revision']==status['savedRevision']==rev

    enter_both = [f'id:composition/{outer}', 'id:source/source', 'id:source/source']
    sync = ['id:stage/syncBack']
    seek = ['id:transport/seek', 'type:8.5', 'key:enter']
    for label, target, time, depth, actions in [
        ('meter', meter, 5.5, 2, []),
        ('split', inner, 2, 1, sync),
        ('intake', outer, 0, 0, sync * 2),
        ('seek', outer, 7, 0, seek + sync * 2)
    ]:
        gui = subprocess.run([bin_dir/'cutrans','--studio','--silent','--environment','河口采样',
                              '--nanoui-script='+';'.join(enter_both + actions),
                              '--nanoui-snapshot='+str(proof/(label+'.png'))],
                             capture_output=True, text=True, timeout=25, check=True)
        r = json.loads(gui.stdout)
        assert (r['id'],r['time'],r['depth'],r['revision'])==(target,time,depth,rev), r
        report['gui'].append({k:r[k] for k in ('id','time','depth','revision')})
    (proof/'results.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n')
    print(report)


if __name__=='__main__':
    with tempfile.TemporaryDirectory(dir=os.environ['CUTRANS_SCRATCH_DIR']) as d:
        main(Path(d))
