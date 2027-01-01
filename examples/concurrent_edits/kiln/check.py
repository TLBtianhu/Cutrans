"""Run with the frozen SDK path. Developers may also supply an explicit bin dir."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import json, os, subprocess, sys, tempfile, threading, time
from pathlib import Path

sdk = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(sdk))
from client import install_services, Client, ToolError

bin_dir = Path(sys.argv[2]).resolve() if len(sys.argv) > 2 else sdk.parent / "Cutrans 0.46.app/Contents/MacOS"
exe = bin_dir / "cutrans-headless"
proof = Path(os.environ["CUTRANS_PROOF_DIR"])
name = "瓷窑试烧"
events = []
entered = [threading.Event() for _ in range(3)]
origin = time.monotonic()

def log(label, data=None):
    item = dict(t=round(time.monotonic()-origin, 5), event=label, data=data)
    events.append(item)
    print(item, flush=True)

def trace(pipe):
    for line in pipe:
        log(line.strip()[:200])
        if line.startswith("kiln ") and line.endswith("begin\n"):
            entered[int(line[5])].set()

def edit(c, space, i, rev, field, value):
    label = f"{i}.{field}={value}"
    log("start "+label, rev)
    try:
        result = c.call("patch", space=space, id=i, revision=rev,
                        patches=[dict(op="replace", path="/"+field, value=value)])
    except ToolError as e:
        result = e.payload
    log("finish "+label, result)
    return result

def read(c, space, i, stage):
    row = c.call("read",space=space,id=i)
    log(stage, row)
    return row

def wait_file(file, proc):
    end = time.monotonic()+8
    while not file.exists():
        assert proc.poll() is None and time.monotonic()<end, file
        time.sleep(.01)

def run(d):
    home, cti = d/"home", d/"kiln.cti"
    subprocess.run([sys.executable,"-B",sdk/"pack.py",Path(__file__).resolve().parent,cti],check=True)
    install_services(exe, home, sdk.parent / "Plugins")
    with Client(exe,home=home,mode="isolated") as c:
        c.call("install",path=str(cti))
        c.call("env.create",environment=name)
        space = c.call("open",environment=name)["space"]
        ids = [c.call("create",space=space,plugin="clay.kiln")["id"] for _ in range(3)]
    script = f"id:composition/{ids[0]};id:tab/inspector;targets:{d}/ready;live:2;id:field/glaze;targets:{d}/edited;snap:{proof}/glaze.png;live:11"
    cmd = [bin_dir/"cutrans","--studio","--silent","--environment",name,
           f"--nanoui-snapshot={proof}/final.png",f"--nanoui-script={script}"]
    gui = subprocess.Popen(cmd,env=dict(os.environ,CUTRANS_HOME=str(home)),text=True,stderr=subprocess.PIPE)
    thread = threading.Thread(target=trace,args=(gui.stderr,))
    thread.start()
    try:
        wait_file(d/"ready",gui)
        log("ready")
        with ExitStack() as stack:
            clients = [stack.enter_context(Client(exe,home=home,mode="attach")) for _ in range(5)]
            spaces = [c.call("env.list")["spaces"] for c in clients]
            assert all(s == spaces[0] for s in spaces)
            space, = [x["space"] for x in spaces[0] if x["environment"]==name]
            log("attached",spaces)
            writer, reader = clients[-2:]
            base = [read(reader,space,i,"before")["revision"] for i in ids]
            pool = stack.enter_context(ThreadPoolExecutor(max_workers=3))
            requests = [pool.submit(edit,clients[j],space,i,base[j],"peak",1280+j) for j,i in enumerate(ids)]
            assert all(e.wait(5) for e in entered)
            for j,(field,value) in enumerate([("hold",32),("peak",1190),("limit",1200)]):
                edit(writer,space,ids[j],base[j],field,value)
                assert read(reader,space,ids[j],"during")["value"][field]==value
            wait_file(d/"edited",gui)
            gui_row = read(reader,space,ids[0],"gui")
            answers = [r.result(timeout=22) for r in requests]
            final = [read(reader,space,i,"after") for i in ids]
        assert gui.wait(timeout=15)==0
    finally:
        if gui.poll() is None:
            gui.terminate()
            gui.wait()
        thread.join()
    with Client(exe,home=home,mode="isolated") as c:
        s = c.call("open",environment=name)["space"]
        reopened = [read(c,s,i,"reopened") for i in ids]
    assert reopened == final
    assert gui_row["value"]["glaze"]
    assert final[0]["value"]==dict(glaze=True,hold=32,limit=1300,peak=1280)
    assert final[1]["value"]==dict(glaze=False,hold=15,limit=1300,peak=1190)
    assert final[2]["value"]==dict(glaze=False,hold=15,limit=1200,peak=1100)
    assert all(row["revision"]==base[0]+5 for row in final)
    assert answers[0]["revision"] == base[0]+5
    assert answers[1]["err"] == "Conflict" and "/peak" in answers[1]["message"]
    assert answers[2]["err"] == "PluginValidationFailed" and "窑具耐温" in answers[2]["message"]
    evidence = [x for x in events if x["event"] in ("during","gui")]
    assert [x["data"]["revision"] for x in evidence] == list(range(base[0]+1,base[0]+5))
    for j, expected_calls in enumerate([1, 1, 2]):
        starts = [x["t"] for x in events if x["event"]==f"kiln {j} begin"]
        ends = [x["t"] for x in events if x["event"]==f"kiln {j} end"]
        assert len(starts) == len(ends) == expected_calls, (j, starts, ends)
        begin, end = starts[0], ends[0]
        assert end-begin >= 4.9
        assert all(begin < x["t"] < end for x in evidence)
        label = f"{ids[j]}.peak={1280+j}"
        duration = next(x["t"] for x in events if x["event"]=="finish "+label) - next(
            x["t"] for x in events if x["event"]=="start "+label)
        log("slow-validation", dict(id=ids[j], invocations=len(starts), requestSeconds=round(duration, 5),
                                    callbackSeconds=[round(b-a, 5) for a,b in zip(starts, ends)]))
    log("passed")

try:
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        run(Path(tmp))
finally:
    (proof/"timeline.json").write_text(json.dumps(events,ensure_ascii=False,indent=2))
