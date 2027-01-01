"""Black-box desktop check. Needs SDK/pack.py, SDK/client.py and the paired macOS app."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time

SRC = Path(__file__).resolve().parent
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("sdk", type=Path)
parser.add_argument("--theme", choices=["light", "dark"], default="dark")
args = parser.parse_args()
SDK = args.sdk.resolve()
BIN = SDK.parent / "Cutrans 0.46.app/Contents/MacOS"
sys.path.insert(0, str(SDK))
from client import install_services, Client, ToolError

PROOF = Path(os.environ["CUTRANS_PROOF_DIR"]) / args.theme
PROOF.mkdir(exist_ok=True)
PLUGIN = "amber.strand"
EDITOR = PLUGIN + "/bench"
ENV = "Bench"
MCP_WIDTH = 173
CONTROL_WIDTH = 197
STAMP = re.compile(r"AMBER (begin|end) (\d+) (\d+) (\d+) (\d+) (\d+) (\d+)\n")
CLOCK = time.time_ns


def callbacks(path):
    events = []
    for phase, token, at, w, h, n, g in STAMP.findall(path.read_text(errors="replace")):
        events.append(dict(phase=phase, token=token, at=int(at), width=int(w),
                           height=int(h), beads=int(n), gold=bool(int(g))))
    return events


def wait_for(probe, seconds=4):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        result = probe()
        if result:
            return result
        time.sleep(.015)
    raise TimeoutError(probe)


def screenshot(path):
    # Use macOS' built-in decoder so this test needs no Python packages.
    bmp = path.with_suffix(".bmp")
    subprocess.run(["/usr/bin/sips", "-s", "format", "bmp", str(path),
                    "--out", str(bmp)], stdout=subprocess.DEVNULL, check=True)
    data = bmp.read_bytes()
    off, _, w, h, _, bpp = struct.unpack_from("<IIiiHH", data, 10)
    assert data[:2] == b"BM" and bpp in (24,32)
    stride = ((w*bpp+31)//32)*4
    teal = red = gold = total = 0
    for y in range(0,abs(h),5):
        for x in range(0,w,5):
            b,g,r = struct.unpack_from("BBB", data, off+stride*y+x*(bpp//8))
            total += 1
            teal += r<51 and 64<g<128 and abs(b-g)<15
            red += r>100 and g<62 and b<85
            gold += r>200 and 150<g<220 and b<80
    return dict(teal=teal, red=red, gold=gold, total=total)


def test(tmp):
    report = {"theme": args.theme, "steps": []}
    def record(title, **data):
        report["steps"].append(dict(step=title,at=CLOCK(),**data))
        print(title, data, flush=True)
        return report["steps"][-1]["at"]

    cti = tmp/"strand.cti"
    subprocess.run([sys.executable,"-B",str(SDK/"pack.py"),str(SRC),str(cti)],check=True)
    home = tmp/"profile"
    home.mkdir()
    os.environ.update(HOME=str(home), CUTRANS_HOME=str(home), CFFIXED_USER_HOME=str(home))
    exe = BIN/"cutrans-headless"
    install_services(exe, os.environ['CUTRANS_HOME'], SDK.parent / "Plugins")
    with Client(exe, mode="isolated") as seed:
        seed.call("install", path=str(cti))
        seed.call("env.create", environment=ENV)
        space = seed.call("open",environment=ENV)["space"]
        for i,count in enumerate([3,8,3],1):
            comp=seed.call("create", space=space, plugin=PLUGIN, title=f"样品 {i}", values={"beads":count})
            assert comp["id"]==i
        seed.call("env.flush",space=space)
    trace = tmp/"stderr.txt"
    before,after=tmp/"during.png",tmp/"after.png"
    script = ";".join(["id:composition/1","live:1.25","id:composition/2",
                       "id:tab/inspector","id:field/gilded","id:tab/stage",
                       "live:0.6",f"snap:{before}","live:4.7"])
    cmd = [BIN/"cutrans","--studio","--environment",ENV,"--silent",f"--nanoui-{args.theme}",
           f"--nanoui-snapshot={after}",f"--nanoui-script={script}"]
    with trace.open("w") as log:
        gui=subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=log, text=True)
    try:
        wait_for(lambda: callbacks(trace),10)
        with ExitStack() as pool:
            a,b,c,d = [pool.enter_context(Client(exe, mode="attach")) for _ in range(4)]
            spaces = [client.call("env.list")["spaces"] for client in (a,b,c,d)]
            assert spaces[0]==spaces[1]==spaces[2]==spaces[3] and len(spaces[0])==1
            s = spaces[0][0]["space"]
            record("attach",pids=[client.process.pid for client in (a,b,c,d)],space=s)
            key = dict(space=s, observer="Alice", viewId="bench")
            obs = dict(**key, id=1, editor=EDITOR, request=dict(width=MCP_WIDTH, height=61))
            control_key = dict(space=s, observer="Dan", viewId="control")
            worker=pool.enter_context(ThreadPoolExecutor(max_workers=2))
            future=worker.submit(a.call,"observe",**obs)
            control=worker.submit(d.call,"observe",**control_key,id=3,editor=EDITOR,
                                  request=dict(width=CONTROL_WIDTH,height=51))
            wait_for(lambda: {MCP_WIDTH,CONTROL_WIDTH} <= {e["width"] for e in callbacks(trace)})
            prev = b.call("read",space=s,id=2)
            first_read = record("B reads second sample", **prev)
            updated=b.call("patch",space=s,id=2,revision=prev["revision"],
                           patches=[dict(op="replace",path="/label",value="夏")])
            visible=c.call("read",space=s,id=2)
            record("C sees unrelated B edit",**visible)
            assert updated["revision"]==visible["revision"] and visible["value"]["label"]=="夏"
            prev=c.call("read",space=s,id=1)
            changed=c.call("patch",space=s,id=1,revision=prev["revision"],
                           patches=[dict(op="replace",path="/beads",value=7)])
            fresh=b.call("read",space=s,id=1)
            record("B sees related C edit",**fresh)
            assert fresh["revision"]==changed["revision"] and fresh["value"]["beads"]==7
            def read_gui():
                r=b.call("read",space=s,id=2)
                return r if r["value"]["gilded"] else None
            gold=wait_for(read_gui)
            record("B sees GUI gilding",**gold)
            assert gold["value"]==dict(beads=8,gilded=True,label="夏")
            wait_for(before.exists)
            captured = record("GUI switched and captured")
            try:
                future.result(timeout=8)
            except ToolError as exc:
                record("stale rejected",code=exc.payload["err"])
                assert exc.payload["err"]=="StaleInput"
            else:
                raise AssertionError("obsolete observation was published")
            retained=control.result(timeout=8)
            assert retained["revision"]==visible["revision"]-1
            ptr = dict(**control_key,observation=retained["observation"])
            draft=d.call("pointer",**ptr,phase="down",x=82,y=26,includeValues=True)
            cancelled=d.call("pointer",**ptr,phase="cancel")
            assert draft["values"]["beads"]==5 and cancelled["cancelled"]
            unaffected=c.call("read",space=s,id=3)
            assert unaffected["value"]["beads"]==3 and unaffected["revision"]==gold["revision"]
            record("D retained usable frame, cancelled draft",returnedRevision=retained["revision"],
                   previewBeads=draft["values"]["beads"],**unaffected)
            current=a.call("observe",**obs)
            assert current["revision"]==gold["revision"]
            for phase in ["down","up"]:
                result=a.call("pointer",**key,observation=current["observation"],phase=phase,x=133,y=25)
            final=c.call("read",space=s,id=1)
            record("C sees A fresh gesture",**final)
            assert final["value"]["beads"]==10 and final["revision"]==result["revision"]
            saved=c.call("env.flush",space=s)
            assert saved["savedRevision"]==final["revision"]
        stdout=gui.communicate(timeout=14)[0]
        assert gui.returncode==0,stdout
        status=json.loads(stdout.strip().splitlines()[-1])
        record("GUI final",**{k:status[k] for k in ("space","id","revision","route")})
        assert status["id"]==2 and status["revision"]==final["revision"] and status["space"]==s
        events=callbacks(trace)
        slow=[e for e in events if e["beads"]==3 and e["phase"]=="begin"]
        assert {MCP_WIDTH,CONTROL_WIDTH} <= {e["width"] for e in slow}
        assert any(e["width"] > CONTROL_WIDTH for e in slow)
        for begin in slow:
            end=next(e for e in events if e["token"]==begin["token"] and e["phase"]=="end")
            assert 4.9<(end["at"]-begin["at"])/1e9<7
            assert begin["at"] < first_read < captured < end["at"]
            assert before.stat().st_mtime_ns < end["at"] < after.stat().st_mtime_ns
        start = next(e["at"] for e in slow if e["width"] == MCP_WIDTH)
        report["callbacks"]=events
        report["ctiDigest"]=json.loads(cti.read_text())["sha256"]
        for snapshot in (before,after):
            pixels=screenshot(snapshot)
            record(snapshot.name,**pixels)
            assert pixels["teal"]>pixels["total"]*.1 and pixels["red"]<pixels["total"]*.005 and pixels["gold"]>200
            shutil.copy2(snapshot,PROOF/snapshot.name)
        with Client(exe,mode="isolated") as reopen:
            new_s=reopen.call("open",environment=ENV)["space"]
            for i,expected in [(1,final),(2,gold),(3,unaffected)]:
                got=reopen.call("observe",space=new_s,id=i)
                assert got["value"]==expected["value"]
                record(f"reopen {i}",revision=got["revision"],value=got["value"])
        for event in events + report["steps"]:
            event["msFromA"] = (event["at"] - start) / 1e6
        (PROOF/"amber.json").write_text(json.dumps(report,indent=2,ensure_ascii=False)+"\n")
    finally:
        if gui.poll() is None:
            gui.terminate()
            gui.wait(timeout=10)
        print(trace.read_text(errors="replace"))

if __name__=="__main__":
    if not __debug__:
        raise SystemExit("Checks require Python assertions. Remove -O and PYTHONOPTIMIZE.")
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as work:
        test(Path(work))
