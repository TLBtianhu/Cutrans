"""Black-box tests. Run with CUTRANS_*_DIR set by the managed task."""
import base64, concurrent.futures, contextlib, hashlib, json, os, statistics, subprocess, sys, tempfile, time
from pathlib import Path
from baseline import source, proof, scratch, isolated, digest

dist=Path(os.environ.get("DELTA_DIST","out/releases/Cutrans 0.46 · 构建 109")).resolve()
sdk=dist/"SDK"
app=dist/"Cutrans 0.46.app"/"Contents"/"MacOS"
desktop=app/"cutrans"
host=app/"cutrans-headless"
sys.path.insert(0,str(sdk))
from client import install_services, Client, ToolError

environment="潮沟观测"
delay_ms=2000

def now(): return time.clock_gettime(time.CLOCK_MONOTONIC)

def package(tmp,c,report):
    packages={}
    for name,base in (("estuary",source),("relay",source/"relay")):
        cti=tmp/("delta."+name+".cti")
        libs=["--lib",source] if name=="relay" else []
        subprocess.run([sys.executable,"-B",sdk/"pack.py",base,cti,*libs],cwd=tmp,check=True)
        c.call("install",path=str(cti))
        packages[cti.name]=digest(cti)
    report["packages"]=packages
    c.call("env.create",environment=environment)
    s=c.call("open",environment=environment)["space"]
    src=c.call("create",space=s,plugin="delta.estuary")["id"]
    mid=c.call("create",space=s,plugin="delta.relay",title="内湾图版",values=dict(source=src))["id"]
    top=c.call("create",space=s,plugin="delta.relay",title="潮沟图集",values=dict(source=mid))["id"]
    assert (src,mid,top)==(1,2,3)
    c.call("env.flush",space=s)
    return s

def raw(r): return hashlib.sha256(base64.b64decode(r["rgba"])).hexdigest()

def calc(c,s,n,t,w,h,**args):
    return c.call("observe",space=s,id=n,request=dict(t=t,width=w,height=h),delivery=dict(encoding="rgba"),**args)

def expected(tmp,w,h,angle):
    out=subprocess.check_output([tmp/"cli",str(w),str(h),str(angle),"1"],stderr=subprocess.PIPE)
    return hashlib.sha256(out).hexdigest()

def trace(path):
    result=[]
    for line in path.read_text().splitlines():
        row=line.split()
        if len(row)<2 or row[0]!="DELTA": continue
        if row[1]=="relay" and len(row)==5:
            result.append(dict(event=row[1],at=float(row[2]),source=int(row[3]),t=float(row[4])))
        if row[1]!="relay" and len(row)==8:
            result.append(dict(event=row[1],at=float(row[2]),job=row[3],w=int(row[4]),h=int(row[5]),
                               t=float(row[6]),tide=float(row[7])))
    return result

def histories(rows):
    jobs={}
    for row in rows:
        if "job" in row: jobs.setdefault(row["job"],[]).append(row)
    for job in jobs.values():
        sequence=[r["event"] for r in job]
        assert sequence in (["start","compute","success","joined"],["start","cancelled","joined"],
            ["start","compute","cancelled","joined"]),job
    return list(jobs.values())

@contextlib.contextmanager
def logged_client(path):
    # Client's stdio transport has no stderr option. Redirect only during spawn.
    with contextlib.ExitStack() as stack, path.open("w") as log:
        fd=os.dup(2)
        try:
            os.dup2(log.fileno(),2)
            c=stack.enter_context(Client(host,mode="isolated"))
        finally:
            os.dup2(fd,2)
            os.close(fd)
        yield c

def benchmark(tmp,baseline):
    path=tmp/"benchmark.log"
    data=[]
    launch=now()
    with logged_client(path) as c:
        s=c.call("open",environment=environment)["space"]
        connected=now()
        for i,case in enumerate(baseline["cases"]):
            t,w,h=case["tide"],case["w"],case["h"]
            trials=[]
            for rep in range(9):
                start=now()
                r=calc(c,s,3,t,w,h,stats=True)
                reply=now()
                sha=raw(r)
                finish=now()
                assert sha==case["rgba"] and r["stats"]["renders"]==3
                if i==rep==0: cold=(finish-launch)*1000
                trials.append(dict(roundtrip_ms=1000*(reply-start),decode_and_hash_ms=1000*(finish-reply)))
            data.append(dict(w=w,h=h,tide=t,rgba=sha,roundtrip=trials))
        c.call("close",space=s)
    jobs=histories(trace(path))
    assert len(jobs)==len(data)*9
    for index,item in enumerate(data):
        for trial,job in zip(item["roundtrip"],jobs[index*9:index*9+9]):
            trial["kernel_ms"]=1000*(job[2]["at"]-job[1]["at"])
        warm=item["roundtrip"][1:]
        for k in ("kernel_ms","roundtrip_ms"):
            values=[run[k] for run in warm]
            item["median_"+k]=statistics.median(values)
            item["max_"+k]=max(values)
    return dict(cold_including_process_ms=cold,connect_and_open_ms=(connected-launch)*1000,
                samples=data,stats=True,encoding="rgba",delay_ms=0)

def launch_gui(tmp,script,ms,log):
    args=[desktop,"--studio","--silent","--environment",environment,
          "--nanoui-snapshot="+str(tmp/"window.png"),"--nanoui-script="+script]
    with log.open("w") as e:
        return subprocess.Popen(args,env=dict(os.environ,DELTA_DELAY_MS=str(ms)),
                stdout=subprocess.PIPE,stderr=e,text=True,cwd=tmp)

def prepare_script(tmp):
    def seek(t): return f"id:transport/seek;type:{t};key:enter"
    def marker(name): return f"targets:{tmp/name}"
    def snap(name): return f"snap:{proof/name}.png"
    return ";".join([
        "resize:1220x700",marker("ready"),"live:0.25","id:composition/3",
        seek(2),"live:0.06",seek(3),"live:2.55",snap("t3"),
        marker("offer4"),"live:0.2",seek(4),marker("joined4"),"live:2.6",snap("t4"),
        seek(5),"live:0.06",seek(6),"live:2.6",
        marker("offer7"),"live:0.2",seek(7),marker("joined7"),"live:0.10",seek(8),"live:2.6",
        seek(9),"live:2.55",seek(10),"live:2.85",snap("changed"),
        "id:composition/1","id:tab/inspector","id:field/tide","chord:cmd+a","type:2","key:enter",
        marker("gui_write"),snap("inspector2"),"live:0.8",marker("mcp_write"),snap("inspector3"),
        "id:tab/stage","live:2.8",snap("final"),"live:0.4"])

def exchange(tmp,process,log,peers,pool,report):
    a,b,editor,reader=peers
    def wait(test,description,timeout=12):
        until=now()+timeout
        while process.poll() is None and now()<until:
            value=test()
            if value: return value
            time.sleep(.006)
        raise AssertionError(description)
    def marker(name):
        path=tmp/name
        wait(lambda:path.exists() and path.stat().st_size,name)
        print("marker",name,now(),flush=True)
    def event(t,kind="start",tide=None):
        return wait(lambda:next((r for r in trace(log) if r["event"]==kind and r["t"]==t
                   and (tide is None or r["tide"]==tide)),None),(t,kind,tide))
    s=reader.call("env.list")["spaces"][0]["space"]
    for peer in peers: assert peer.call("open",environment=environment)["space"]==s
    reader.call("frame.watch",space=s,enabled=True)
    first=event(2)
    w,h=first["w"],first["h"]
    screens=[]
    demands=[]
    edits=[]
    seen=[]
    def shown(t,angle,comp=3,check=True):
        def look():
            for r in reader.call("frame.list",space=s)["frames"]:
                if r["desktop"]:
                    if r["frame"] not in {x["frame"] for x in seen}: seen.append(dict(at=now(),**r))
                    if r["id"]==comp and r["request"]["t"]==t: return r
        r=wait(look,("desktop",t))
        pixels=raw(reader.call("frame.get",space=s,frame=r["frame"],delivery=dict(encoding="rgba")))
        ref=expected(tmp,r["sourceWidth"],r["sourceHeight"],angle)
        print("desktop",t,pixels==ref,flush=True)
        screens.append(dict(**r,t=r["request"]["t"],rgba=pixels,cli=ref))
        if check: assert ref==pixels,(t,angle,pixels,ref)
    def request(c,t,replace=False):
        at=now()
        entry=dict(t=t,sent=at,replacement=replace)
        try:
            r=calc(c,s,3,t,w,h,demand="latest",observer="bank",viewId="main")
            entry.update(received=now(),frame=r.get("frame"),revision=r.get("revision"),rgba=raw(r))
        except ToolError as ex:
            entry.update(received=now(),error=ex.payload["err"])
        print("call",entry,flush=True)
        demands.append(entry)
        return entry
    def supersede(f):
        call=pool.submit(request,b,3,True)
        prev=f.result(timeout=4)
        assert prev.get("error")=="Superseded",prev
        return call
    def patch(key,value):
        before=reader.call("read",space=s,id=1)
        at=now()
        editor.call("patch",space=s,id=1,revision=before["revision"],
                    patches=[dict(op="replace",path="/"+key,value=value)])
        after=reader.call("read",space=s,id=1)
        edits.append(dict(at=at,read_at=now(),before=before,after=after))
        assert after["value"][key]==value and after["revision"]==before["revision"]+1
        print("edit",edits[-1],flush=True)
    # GUI first. GUI abandons t=2. The second subscriber should still receive it.
    f=pool.submit(request,a,2)
    event(3)
    result=f.result(timeout=5)
    assert result["rgba"]==expected(tmp,w,h,2)
    shown(3,3)
    # MCP first. Supersede that demand after the stage has joined.
    marker("offer4")
    f=pool.submit(request,a,4)
    event(4)
    marker("joined4")
    replacement=supersede(f)
    shown(4,4)
    assert replacement.result()["rgba"]==screens[0]["rgba"]
    # GUI first. Both leave, first the GUI and then the MCP view.
    event(5)
    f=pool.submit(request,a,5)
    event(6)
    time.sleep(.04)
    replacement=supersede(f)
    event(5,"cancelled")
    shown(6,6)
    assert replacement.result()["rgba"]==screens[0]["rgba"]
    # MCP first. Both leave in the reverse order.
    marker("offer7")
    f=pool.submit(request,a,7)
    event(7)
    marker("joined7")
    replacement=supersede(f)
    event(8)
    event(7,"cancelled")
    shown(8,8)
    assert replacement.result()["rgba"]==screens[0]["rgba"]
    # A change to a note must not alter the pixels. A tide change must.
    for t,key,value,angle in [(9,"note","东岸",9),(10,"tide",1,11)]:
        event(t)
        f=pool.submit(request,a,t)
        time.sleep(.09)
        patch(key,value)
        result=f.result(timeout=6)
        shown(t,angle)
    # Read back a GUI edit while the inspector is visible, then reverse direction.
    marker("gui_write")
    before=reader.call("read",space=s,id=1)
    assert before["value"]==dict(tide=2,note="东岸")
    time.sleep(.32)
    patch("tide",3)
    marker("mcp_write")
    for name,value in [("gui_write",2),("mcp_write",3)]:
        matches=[v for v in json.loads((tmp/name).read_text()) if v["id"]=="field/tide"]
        assert len(matches)==1 and float(matches[0]["value"].split()[0])==value,matches
        report["gui"][name]=matches[0]
    shown(0,3,1)
    reader.call("frame.watch",space=s,enabled=False)
    editor.call("env.flush",space=s)
    report["gui"].update(frames=screens,observed=seen)
    report["mcp"].update(demands=demands,edits=edits,gui_readback=before,space=s)
    
def test_gui(tmp,report):
    log=tmp/"desktop.log"
    p=launch_gui(tmp,prepare_script(tmp),delay_ms,log)
    try:
        until=now()+12
        while not (tmp/"ready").exists() and p.poll() is None and now()<until: time.sleep(.01)
        with contextlib.ExitStack() as stack:
            peers=[stack.enter_context(Client(host,mode="attach")) for _ in range(4)]
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                exchange(tmp,p,log,peers,pool,report)
        out=p.communicate(timeout=10)[0]
        assert p.returncode==0
        report["gui"]["window"]=json.loads(out)
    finally:
        if p.poll() is None:
            p.terminate()
            p.wait(timeout=10)
        print(log.read_text()[-7600:],flush=True)
    report["gui"]["trace"]=trace(log)
    report["gui"]["delay_ms"]=delay_ms
    histories(trace(log))

def reopen(tmp,report):
    with Client(host,mode="isolated") as c:
        s=c.call("open",environment=environment)["space"]
        saved=c.call("read",space=s,id=1)
        assert saved["value"]==dict(note="东岸",tide=3)
        sha=raw(calc(c,s,3,0,320,180))
        assert sha==expected(tmp,320,180,3)
        report["mcp"]["reopened"]=dict(saved=saved,rgba=sha)
        c.call("close",space=s)
    p=launch_gui(tmp,"resize:1220x700;id:composition/3;live:0.4;snap:"+str(proof/"reopen.png")+
                 ";id:composition/1;id:tab/inspector;targets:"+str(tmp/"reopen"),0,tmp/"reopen.log")
    out=p.communicate(timeout=12)[0]
    assert p.returncode==0
    fields={v["id"]:v["value"] for v in json.loads((tmp/"reopen").read_text()) if v["id"].startswith("field/")}
    assert fields["field/note"]=="东岸" and float(fields["field/tide"].split()[0])==3
    report["gui"]["reopened"]=dict(fields=fields,window=json.loads(out))

def main():
    base=proof/"baseline.json"
    baseline=json.loads(base.read_text())
    for n,sha in baseline["sources"].items(): assert digest(source/n)==sha
    report=dict(host=digest(host),desktop=digest(desktop),sdk=digest(dist/"Cutrans-SDK-0.46.zip"),
                baseline=digest(base),mcp={},gui={})
    with tempfile.TemporaryDirectory(dir=scratch) as t:
        tmp=Path(t)
        os.environ.update(isolated(tmp))
        os.environ.pop("DELTA_DELAY_MS",None)
        subprocess.run(["clang","-O2","-std=c11",source/"estuary.c",source/"cli.c","-o",tmp/"cli"],cwd=tmp,check=True)
        install_services(host, os.environ['CUTRANS_HOME'], sdk.parent / "Plugins")
        with Client(host,mode="isolated") as c:
            s=package(tmp,c,report)
            c.call("close",space=s)
        report["mcp"]["benchmark"]=benchmark(tmp,baseline)
        test_gui(tmp,report)
        reopen(tmp,report)
    report["gui"]["screenshots"]={p.name:digest(p) for p in proof.glob("*.png")}
    report["files"]={n:digest(source/n) for n in ("plugin.c","plugin.json","relay/plugin.c","relay/plugin.json","integrate.py")}
    (proof/"integration.json").write_text(json.dumps(report,indent=2,ensure_ascii=False))
    print("PASS",proof)
if __name__=="__main__": main()
