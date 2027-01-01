"""Exercise the same shared reference through a real desktop and the public MCP."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services
from editing.cut_slow import options, save, sha

NAME = '视图改指'
PLUGIN = 'views.rig'
edge = dict(id=2, path='/tracks/@dry/source', **{'from': 1})


def verify_views(args, work, proof):
    sys.path.insert(0, str(args.sdk))
    from client import Client, ToolError
    src = work / PLUGIN
    src.mkdir()
    tracks = dict(type="array", title="轨道", label="name", identity=True, items=dict(type="object", fields={
        "name": dict(type="string", title="轨道名称"),
        "source": dict(type="ref", title="来源", format="views.stage", locate="identity"),
        "level": dict(type="integer", title="增益")}))
    spec = dict(abi=46, name=PLUGIN, title="左右试听", formats={"views.stage": {"present": "value"}},
                schema=dict(type="object", fields=dict(tracks=tracks, gain=dict(type="integer", title="公共增益"))),
                projection="views.stage")
    (src / "plugin.json").write_text(json.dumps(spec))
    (src / "plugin.c").write_text("""
#include "Cutrans.h"
#include <stdlib.h>
#include <unistd.h>
#include <poll.h>
CTV ct_render(CT *c,CTV v){ return v; }
CTV ct_validate(CT *c,CTV v) {
    CTV rows=c->get(v,"tracks");
    if (!c->count(rows)) return NULL;
    double source=c->number(c->get(c->at(rows,0),"source"));
    const char *fd=getenv("RELINK_PROBE");
    if (fd && source>1) {
        struct pollfd waiter={atoi(fd),POLLIN,0};
        char ok;
        write(waiter.fd,"R",1);
        if (poll(&waiter,1,2700)<=0 || read(waiter.fd,&ok,1)!=1) return c->str(c,"race timeout");
    }
    return NULL;
}
""")
    archive = work / 'stage.cti'
    subprocess.run([sys.executable, '-B', args.sdk / "pack.py", src, archive], cwd=work, check=True)
    home = work / 'user'
    env = dict(HOME=str(work), TMPDIR=str(work)+'/', CFFIXED_USER_HOME=str(work),
               CUTRANS_RUNTIME=str(args.runtime), CUTRANS_HOME=str(home), PATH='/no-tools')
    record = dict(app=sha(args.desktop), host=sha(args.host), rejected=[], windows={})

    prepare_services(args.host, home, env=env)
    def connect(mode='isolated'):
        client = Client(args.host, home=home, mode=mode)
        client.env.update(env)
        return client

    def use(c):
        return c.call('open', environment=NAME)['space']

    def read(c, space):
        return c.call('read', space=space, id=2, references=True)

    def launch(tag, steps, theme='dark', callback=None, active=2, probe=None):
        targets = work / (tag + '.json')
        cmd = [args.desktop, '--studio', '--silent', '--id', str(active), '--environment', NAME,
               '--nanoui-' + theme, f'--nanoui-snapshot={proof}/{tag}.png',
               f'--nanoui-script=resize:840x600;live:0.25;{steps};live:0.25;targets:{targets};']
        transport = {} if probe is None else dict(pass_fds=(probe.fileno(),))
        run_env = env if probe is None else dict(env, RELINK_PROBE=str(probe.fileno()))
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, env=run_env, cwd=work, **transport)
        try:
            if callback:
                callback()
            data = proc.communicate(timeout=24)[0]
            assert proc.returncode == 0, (tag, proc.returncode)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        body = json.loads(data)
        controls = {x['id']: x for x in json.loads(targets.read_bytes())}
        body['saved'] = controls['studio/persistence']['label']
        record['windows'][tag] = body
        print(tag, body['id'], body['saved'], body['sharedSources'], flush=True)
        return body, controls

    with connect() as c:
        c.call('install', path=str(archive))
        c.call('env.create', environment=NAME)
        s = use(c)
        def create(**values):
            return c.call('create', space=s, plugin=PLUGIN, **values)
        assert create(title='主唱', values=dict(gain=7))['id'] == 1
        rows = [{'$id': name, 'name': label, 'source': 1, 'level': n} for n, (name, label) in
                enumerate([('dry','原声'), ('wet','混响')])]
        assert create(title='混音台', values=dict(tracks=rows, gain=1))['id'] == 2
        before = read(c,s)
        rev = before['revision']
        assert len(before['references']) == 2, before
        assert [it['path'] for it in before['references']] == [edge['path'],'/tracks/@wet/source']
        assert [it['label'] for it in before['references']] == ['原声','混响']
        for bad in [dict(rebind=dict(edge,path='/gain'),revision=rev),
                    dict(rebind=dict(edge,path='/tracks/0/source'),revision=rev),
                    dict(rebind=dict(edge,**{'from': 2}),revision=rev),
                    dict(rebind=edge,revision=rev-1), dict(rebind=edge),
                    dict(rebind=edge,values=dict(gain=4),revision=rev)]:
            try:
                create(**bad)
                raise AssertionError(('accepted invalid rebind',bad))
            except ToolError as err:
                record['rejected'].append(err.payload['err'])
        assert read(c,s) == before
        fork = create(rebind=edge,revision=rev)
        assert fork['id'] == 3 and fork['revision'] == rev+1
        assert [i['source'] for i in read(c,s)['value']['tracks']] == [3,1]
        c.call('undo', space=s)
        again = read(c,s)
        assert again['value'] == before['value']
        assert set(c.call('state',space=s)['comps']) == {'1','2'}
        record.update(edges=before['references'],mcpFork=fork,mcpUndo=again['revision'])
        c.call('env.flush',space=s)
    opened, controls = launch('references', 'id:usage/open')
    assert opened['sharedSources'] == 1 and 'usage/edit/2/tracks/@dry/source' in controls
    own, controls = launch('row', 'id:usage/open;id:usage/edit/2/tracks/@wet/source', theme='light')
    assert own['selectionPath'] == '/tracks' and own['selection'] == ['wet'], own
    source, controls = launch('source', 'id:usage/open;id:usage/original/1;id:navigation/choice/1')
    assert source['id'] == 1 and source['depth'] == 1
    forked, _ = launch('copy', 'id:usage/open;id:usage/copy/2/tracks/@dry/source;id:usage/confirm/2/tracks/@dry/source',theme='light')
    with connect() as c:
        s = use(c)
        winner = read(c,s)
        assert [i['source'] for i in winner['value']['tracks']] == [forked['id'],1] and forked['id'] > 3
        assert c.call('read',space=s,id=forked['id'])['value']['gain'] == 7
        c.call('patch',space=s,id=2,patches=[dict(op='replace',path=edge['path'],value=1)])
        c.call('delete',space=s,id=forked['id'])
        assert read(c,s)['value'] == before['value']
        c.call('env.flush',space=s)

    marker = work / 'ready.json'
    def change():
        for _ in range(400):
            if marker.is_file() and marker.stat().st_size:
                break
            time.sleep(.02)
        else:
            raise RuntimeError('desktop marker missing')
        with connect('attach') as c:
            s = use(c)
            record['concurrent'] = c.call('patch',space=s,id=1,patches=[dict(op='replace',path='/gain',value=99)])
    steps = 'id:tab/cut;id:cut/text;chord:cmd+a;type:{"gain":13,"tracks":[]};targets:' + str(marker) + ';live:1.25;id:cut/commit;live:0.25'
    conflict, controls = launch('conflict', steps, theme='light', callback=change, active=1)
    assert conflict['localEdits'] == dict(conflicts=1, drafts=1, pending=0), conflict
    assert '冲突' in conflict['saved'] and '已保存' in conflict['saved']
    assert json.loads(controls['cut/text']['value'])['gain'] == 13
    with connect() as c:
        s = use(c)
        assert c.call('read',space=s,id=1)['value']['gain'] == 99
        other = c.call('create',space=s,plugin=PLUGIN,title='现场',values=dict(tracks=rows))['id']
        edges = read(c,s)['references']
        assert {r['id'] for r in edges} == {2,other} and len(edges) == 4
        assert 'references' not in c.call('read',space=s,id=2,references=False)
        record['crossOwners'] = edges
        c.call('env.flush',space=s)

    # This barrier fires inside validation of the changed reference. A second
    # operator modifies its source before the candidate graph can be published.
    marker = work / 'race.json'
    left,right = socket.socketpair()
    with left, right:
        left.settimeout(6)
        def interrupt():
            for _ in range(400):
                if marker.is_file() and marker.stat().st_size:
                    break
                time.sleep(.02)
            else:
                raise RuntimeError('race marker missing')
            with connect('attach') as a, connect('attach') as b, ThreadPoolExecutor(1) as pool:
                s = use(a)
                before = a.call('state',space=s)
                future = pool.submit(a.call,'create',space=s,plugin=PLUGIN,revision=before['revision'],rebind=edge)
                assert left.recv(1) == b'R'
                try:
                    updated = b.call('patch',space=s,id=1,patches=[dict(op='replace',path='/gain',value=101)])
                finally:
                    left.sendall(b'Y')
                try:
                    future.result(timeout=5)
                    raise AssertionError('stale fork was committed')
                except ToolError as err:
                    assert err.payload['err'] == 'StaleRevision', err.payload
                now = a.call('state',space=s)
                assert updated['revision'] == now['revision'] == before['revision']+1
                assert now['next'] == before['next'] and now['comps']['2'] == before['comps']['2']
                assert now['comps']['1']['values']['gain'] == 101
                record['race'] = dict(error='StaleRevision',next=now['next'],revision=now['revision'])
        launch('race', 'id:usage/open;targets:'+str(marker)+';live:1.35',callback=interrupt,probe=right)
    save(proof / 'views34.json', record)


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(dir=os.environ['CUTRANS_SCRATCH_DIR']) as tmp:
        verify_views(options(), Path(tmp),Path(os.environ['CUTRANS_PROOF_DIR']))
