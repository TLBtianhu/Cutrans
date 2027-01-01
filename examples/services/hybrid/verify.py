"""Build using just the published SDK, then exercise the sibling signed app."""
import base64
from contextlib import contextmanager
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time

source = Path(__file__).resolve().parent
sdk = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(sdk))
from client import Client, install_services

app = sdk.parent / "Cutrans 0.46.app/Contents/MacOS/cutrans"
headless = app.with_name("cutrans-headless")
plugins = sdk.parent / "Plugins"
proof = Path(os.environ["CUTRANS_PROOF_DIR"]).resolve()
environment = "廊下回声"
plugin = "field.echo"
editor = plugin + "/lab"


def run(*args, **kwargs):
    result = subprocess.run(args, text=True, capture_output=True, timeout=100, **kwargs)
    if result.returncode:
        print(result.stdout[-1000:], result.stderr[-2000:])
        result.check_returncode()
    return result.stdout.strip()


def setup(work, report):
    home = work / "home"
    home.mkdir()
    os.environ.update(TMPDIR=str(work), CUTRANS_HOME=str(home),
                      ZIG_LOCAL_CACHE_DIR=str(work / "zig-local"),
                      ZIG_GLOBAL_CACHE_DIR=str(work / "zig-global"))
    cti = work / (plugin + ".cti")
    run(sys.executable, "-B", sdk / "pack.py", source, cti, "--lib", sdk / "deps/ct.media", cwd=work)
    report["ctiSHA256"] = digest(cti.read_bytes())
    report["sources"] = {f:digest((source/f).read_bytes()) for f in ("plugin.json","plugin.c","verify.py")}
    services = install_services(headless, home, plugins,
                                services=["gui", "mcp", "encode.png", "encode.wav"])
    with Client(headless, home=home, mode="isolated") as c:
        for package in [plugins / "ct.media.cti", cti]:
            c.call("install", path=str(package))
        c.call("env.create", environment=environment)
        s = c.call("open", environment=environment)["space"]
        n = c.call("create", space=s, plugin=plugin, title="廊下试声")["id"]
        report["initial"] = client_data(c, s, n)
        assert c.call("env.flush", space=s)["savedRevision"] == 1
        report["installed"] = services
    return home, n


def gui_cmd(work, n, script, *, dark=False, size="1060x780"):
    return [app, "--studio", "--silent", "--environment", environment,
            *(["--nanoui-dark"] if dark else []),
            f"--nanoui-snapshot={work}/window.png",
            f"--nanoui-script=resize:{size};id:composition/{n};id:tab/inspector;live:0.25;" + script]


def digest(data):
    return sha256(data).hexdigest()


def waveform(observation, rate, frames):
    data = base64.b64decode(observation["audio"])
    assert data[:4] == b"RIFF" and data[8:12] == b"WAVE"
    sections = {}
    cursor = 12
    while cursor+8 <= len(data):
        tag, size = struct.unpack_from("<4sI", data, cursor)
        sections[tag] = data[cursor+8:cursor+8+size]
        cursor += 8 + size + size%2
    assert struct.unpack_from("<HHI", sections[b"fmt "]) == (3, 2, rate)
    assert len(sections[b"data"]) == frames*8
    return sections[b"data"]


def arrival_samples(values, rate):
    out = []
    for shift in [-1, 1]:
        dx = values["pairX"] + shift - values["sourceX"]
        out.append([
            int(math.hypot(dx, values["pairY"] + sign*values["sourceY"])*rate/343 + .5)
            for sign in [-1, 1]])
    return out


def client_data(c, s, n, rate=48000):
    req = dict(t=0, width=640, height=360, rate=rate, frames=round(.08*rate))
    both = c.call("observe", space=s, id=n, request=req, delivery={"encoding":"rgba"})
    raw = base64.b64decode(both["rgba"])
    pcm = waveform(both, rate, req["frames"])
    assert len(raw) == 640*360*4
    return dict(rgba=digest(raw), pcm=digest(pcm))


def world_point(w, h, x, y):
    pad = .055 * min(w, h)
    side = w >= 2.28 * h and w >= 480
    right, bottom = (w*.61, h) if side else (w, h*.68)
    metre = min((right-2*pad)/16, (bottom-2*pad)/8)
    return right*.5 + (x-8)*metre, bottom*.5 + (y-4)*metre


def views(c, peer, s, n, report):
    item = dict(space=s, id=n)
    read = c.call("read", **item)
    assert read["revision"] == 2
    assert read["value"] == dict(sourceX=3, sourceY=2, pairX=11, pairY=6, reflection=.65)
    report["guiEdit"] = read
    before = client_data(c, s, n)
    assert all(before[key]!=report["initial"][key] for key in before)
    report["afterDrag"] = before
    stage, = c.call("view.list", space=s)["views"]
    window = {key:stage[key] for key in ("space","observer","viewId")}
    attached = c.call("view.attach", **window)
    assert attached["connections"] == 2 and attached["id"] == n
    c.call("view.update", **window, position={"t":.024}, generation=attached["generation"],
           states={"desktop":dict(type="ct.gui/desk", value=dict(source=editor, aspect=-1)),
                   "timeline":dict(type="ct.timeline/range", value=dict(first=0, span=1))})
    source_key = dict(space=s, observer="tech", viewId="emitter")
    pair_key = dict(space=s, observer="tech", viewId="receivers")
    for key, tool, grid, t in [(source_key, "source", True, 0), (pair_key, "pair", False, .04)]:
        c.call("view.create", **key, id=n, position={"t":t})
        c.call("view", **key, id=n, editor=editor, settings=dict(tool=tool,grid=grid))
    assert peer.call("view.attach", **pair_key)["connections"] == 2
    assert peer.call("state", **pair_key)["view"]["settings"] == dict(tool="pair",grid=False)
    assert c.call("state", **source_key)["view"]["settings"] == dict(tool="source",grid=True)
    assert peer.call("read", **item) == read
    assert client_data(peer, s, n) == before

    def stroke(client, key, x, y):
        observed = client.call("observe", **key, id=n, editor=editor, request={"width":640,"height":360},
                               delivery={"encoding":"none"})
        assert observed["pointer"] and observed["observation"]
        def send(phase, x=0, y=0, *, include_values=False):
            xx, yy = world_point(640,360,x,y)
            return client.call("pointer", **key, observation=observed["observation"],
                               phase=phase, includeValues=include_values, **({} if phase=="cancel" else dict(x=xx,y=yy)))
        send("down",x,y)
        return send

    cancel = stroke(c, source_key, 3, 2)
    assert cancel("drag",10,4,include_values=True)["values"]["sourceX"] == 10
    assert peer.call("read", **item) == read
    assert cancel("cancel")["cancelled"]
    assert peer.call("read", **item) == read
    # Detach mid-stroke. The named view itself survives.
    abandoned = stroke(peer, pair_key, 11, 6)
    abandoned("drag",7,5)
    peer.call("view.detach", **pair_key)
    assert c.call("view.attach", **pair_key)["connections"]==1
    assert peer.call("view.attach", **pair_key)["position"]["t"] == .04
    assert peer.call("read", **item) == read

    overlap = stroke(c, source_key, 3, 2)
    overlap("drag",4,3)
    move = stroke(peer, pair_key, 11, 6)
    trial = move("drag", 9, 6, include_values=True)
    assert trial["values"]["pairX"] == 9 and trial["values"]["sourceX"] == 3
    assert c.call("read", **item) == read
    def draft(client, key):
        frame = client.call("observe", **key, id=n, preview=True,
                            request={"signal":"image","width":640,"height":360},delivery={"encoding":"rgba"})
        assert frame["preview"]
        return digest(base64.b64decode(frame["rgba"]))

    source_draft = draft(c, source_key)
    pair_draft = draft(peer, pair_key)
    assert len({source_draft,pair_draft,before["rgba"]})==3
    assert client_data(c,s,n)==before
    assert move("up",9,6)["revision"] == 3
    after = c.call("read", **item)
    assert after["revision"] == 3 and after["value"] == dict(read["value"], pairX=9)
    assert client_data(peer,s,n)["rgba"] == pair_draft
    assert overlap("up",4,3)["revision"] == 4
    combined = peer.call("read", **item)
    assert combined["value"] == dict(after["value"],sourceX=4,sourceY=3)
    report["overlap"] = dict(sourceDraft=source_draft,pairDraft=pair_draft,combined=combined)
    c.call("undo",space=s)
    restored = c.call("read",**item)
    assert restored["value"]==after["value"] and restored["revision"]==5
    assert c.call("view.attach", **source_key)["position"]["t"] == 0
    assert c.call("view.attach", **window)["position"]["t"] == .024
    report["views"] = c.call("view.list", space=s)["views"]
    report["mcpEdit"] = restored
    assert c.call("env.flush", space=s)["savedRevision"]==5
    report["final"] = client_data(c, s, n)
    assert all(report["final"][key]!=before[key] for key in before)


def signals(c, s, n, report, rate):
    item = dict(space=s,id=n)
    size = round(.08*rate)
    req = dict(t=0,width=640,height=360,rate=rate,frames=size)
    both = c.call("observe", **item, request=req, delivery={"encoding":"rgba"})
    raw = base64.b64decode(both["rgba"])
    pcm = waveform(both,rate,size)
    rgba = c.call("observe", **item, request=dict(req,signal="image"), delivery={"encoding":"rgba"})
    assert base64.b64decode(rgba["rgba"]) == raw

    def block(start, length):
        result = c.call("observe", **item, request=dict(signal="audio",rate=rate,t=start/rate,frames=length))
        assert result["channels"]==2 and result["latency"]==0
        return waveform(result,rate,length)

    assert block(0,size)==pcm
    channels = list(struct.iter_unpack("<2f", pcm))
    expected = arrival_samples(report["mcpEdit"]["value"], rate)
    measured, pixels = [], []
    for channel in range(2):
        starts = [i for i, row in enumerate(channels) if row[channel] and (not i or not channels[i-1][channel])]
        measured.append(starts)
        assert starts == expected[channel]
        assert sum(bool(row[channel]) for row in channels) == 8
        for start in starts:
            taps = [channels[start+k][channel] for k in range(4)]
            a = taps[0]
            assert 0 < a <= .35 and taps == [a, .5*a, -.5*a, -a]
        # 640x360 projection. Read each stem's centre from the actual pixels
        # just above its baseline, then compare with the measured waveform.
        y = round(244.8 + (channel+.81)*51.66 - 3)
        for at, rgb in zip(starts, ["42e6c1","ffb95d"]):
            hit = [x+.5 for x in range(640)
                   if raw[4*(y*640+x):4*(y*640+x)+3] == bytes.fromhex(rgb)]
            assert hit
            delta = abs(sum(hit)/len(hit) - (30.2 + 579.6*at/(rate*.070)))
            assert delta < 1
            pixels.append(round(delta,4))
    # Deliberately split through the middle of the four pulses.
    cuts = [0] + sorted(start+2 for ch in measured for start in ch) + [size]
    blocks = list(zip(cuts, cuts[1:]))
    chunks = {a:block(a,b-a) for a,b in reversed(blocks)}
    assert b"".join(chunks[a] for a,_ in blocks)==pcm
    assert block(rate-7, size+7)==bytes(7*8)+pcm
    return dict(rate=rate, expectedSamples=expected, measuredSamples=measured, blocks=len(blocks),
                maxStemErrorPixels=max(pixels), pcmSHA256=digest(pcm), rgbaSHA256=digest(raw))


@contextmanager
def basic():
    with subprocess.Popen([headless,"run","--isolated"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          encoding="utf-8") as proc:
        def call(op, **args):
            proc.stdin.write(json.dumps(dict(op=op,args=args))+"\n")
            proc.stdin.flush()
            result=json.loads(proc.stdout.readline())
            assert "err" not in result, result
            return result
        try:
            yield call
        finally:
            proc.stdin.close()
            proc.wait(timeout=15)
            assert proc.returncode==0


def reopen(work, home, n, report):
    with Client(headless, home=home, mode="isolated") as c:
        s = c.call("open", environment=environment)["space"]
        assert c.call("read", space=s, id=n)==report["mcpEdit"]
        assert client_data(c,s,n)==report["final"]
        report["signals"] = [signals(c,s,n,report,rate) for rate in (44100,48000)]
        pic = c.call("observe", space=s,id=n,request={"signal":"image","width":960,"height":540,"t":.024})
        (work/"projection.png").write_bytes(base64.b64decode(pic["image"]))
        c.call("patch", space=s,id=n,revision=5,patches=[dict(op="replace",path="/reflection",value=0)])
        muted = c.call("observe",space=s,id=n,request=dict(signal="audio",rate=48000,frames=3840))
        samples = list(struct.iter_unpack("<2f", waveform(muted,48000,3840)))
        for i, (direct, _) in enumerate(report["signals"][1]["measuredSamples"]):
            assert [k for k,row in enumerate(samples) if row[i]]==list(range(direct,direct+4))
        c.call("undo",space=s)
        assert client_data(c,s,n)==report["final"]
        assert c.call("env.flush",space=s)["savedRevision"]==7
        export = c.call("env.export", space=s, path=str(work/"handoff"), includePackages=True)
        report["dependencies"] = export["packages"]
        assert set(export["packages"])=={plugin,"ct.media"}
        rel = Path("Environments")/environment/"Compositions"/f"{n}.cut"
        first_cut = work/"handoff"/rel
        cut = first_cut.read_bytes()
        assert json.loads(cut)["values"]==report["mcpEdit"]["value"]
        for item in ["ct.gui","ct.ui.schema","ct.ui.canvas","ct.png"]:
            c.call("uninstall",plugin=item)
        assert {r["service"] for r in c.call("service.list")["services"]}=={"mcp","encode.wav"}
        report["withoutGui"] = client_data(c,s,n)
        assert report["withoutGui"]==report["final"]
    with basic() as call:
        call("uninstall",plugin="ct.mcp")
        assert [r["service"] for r in call("service.list")["services"]]==["encode.wav"]
        s = call("open",environment=environment)["space"]
        req = dict(t=0,width=640,height=360,rate=48000,frames=3840)
        result = call("observe",space=s,id=n,request=req,delivery={"encoding":"rgba"})
        report["withoutMcp"] = dict(rgba=digest(base64.b64decode(result["rgba"])),
                                    pcm=digest(waveform(result,48000,3840)))
        assert report["withoutMcp"]==report["final"]
        call("uninstall",plugin="ct.wav")
        assert call("service.list")["services"]==[]
        rgba = call("observe",space=s,id=n,request=dict(req,signal="image"),delivery={"encoding":"rgba"})
        report["noServicesRgba"] = digest(base64.b64decode(rgba["rgba"]))
        assert report["noServicesRgba"]==report["final"]["rgba"]
        export = call("env.export",space=s,path=str(work/"without"),includePackages=True)
        assert export["revision"]==7 and export["packages"]==report["dependencies"]
        second_cut = work/"without"/rel
        assert second_cut.read_bytes()==cut
        report["cutSHA256"] = digest(cut)


def main(work):
    report = dict(sdk=sdk.parent.name)
    home,n = setup(work, report)
    targets = work / "targets.json"
    first = json.loads(run(*gui_cmd(work,n,f"targets:{targets}")))
    assert first["revision"]==1
    (work/"layout.png").write_bytes((work/"window.png").read_bytes())
    surfaces = [el for el in json.loads(targets.read_bytes()) if el["action"]=="editSurface"]
    assert len(surfaces)==1 and surfaces[0]["available"]
    r = surfaces[0]["rect"]

    def pos(x,y):
        xx, yy = world_point(r["w"], r["h"], x, y)
        return f"{r['x']+xx:.3f},{r['y']+yy:.3f}"

    ready = work / "after.json"
    script = (f"down:{pos(4,4)};move:{pos(3,2)};up;live:0.15;snap:{work}/dark.png;"
              f"id:tab/stage;live:0.1;targets:{ready};live:4")
    with subprocess.Popen(gui_cmd(work,n,script,dark=True), stdout=subprocess.PIPE, text=True) as gui:
        deadline=time.monotonic()+8
        while not ready.exists() and gui.poll() is None and time.monotonic()<deadline:
            time.sleep(.02)
        assert ready.exists()
        with Client(headless, home=home, mode="attach") as c, Client(headless, home=home, mode="attach") as peer:
            s = c.call("env.list")["spaces"][0]["space"]
            views(c,peer,s,n,report)
        result = json.loads(gui.communicate(timeout=12)[0])
        assert gui.returncode==0 and result["revision"]==5, result
        assert result["time"]==.024 and result["view"]==editor and result["viewReads"]>=1
        report["window"]={k:result[k] for k in ("revision","view","time","observer","viewId","viewReads")}
        print(report["window"])
    reopen(work, home, n, report)
    stage_image=(work/"window.png").read_bytes()
    # A second home receives the exported work without the original profile.
    fresh = work/"fresh"
    fresh.mkdir()
    os.environ["CUTRANS_HOME"]=str(fresh)
    with basic() as call:
        call("env.import", path=str(work/"without"),environment=environment)
        s = call("open",environment=environment)["space"]
        assert call("service.list")["services"] == []
        image = call("observe",space=s,id=n,request=dict(width=640,height=360,signal="image"),
                     delivery={"encoding":"rgba"})
        assert digest(base64.b64decode(image["rgba"])) == report["final"]["rgba"]
    report["freshServices"] = install_services(headless,fresh,plugins,services=["gui"])
    assert set(report["freshServices"])=={"ct.gui","ct.ui.schema","ct.ui.canvas"}
    narrow = json.loads(run(*gui_cmd(work,n,f"targets:{targets}",size="790x700")))
    assert narrow["revision"]==7 and narrow["id"]==n and not narrow["message"],narrow
    surface, = [el for el in json.loads(targets.read_bytes()) if el["action"]=="editSurface"]
    assert surface["available"]
    report["narrowSurface"] = surface["rect"]
    (work/"narrow.png").write_bytes((work/"window.png").read_bytes())
    (proof/"window.png").write_bytes(stage_image)
    for filename in ("layout.png","dark.png","projection.png","narrow.png"):
        (proof/filename).write_bytes((work/filename).read_bytes())
    (proof/"report.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n")
    print(report["signals"])
    print("PASS", proof)


if __name__=="__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        main(Path(tmp).resolve())
