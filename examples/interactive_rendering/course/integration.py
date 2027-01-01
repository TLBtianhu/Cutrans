"""From this directory: python3 -B integration.py "/path/to/release"."""
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import tempfile
import time

release = Path(sys.argv[1]).resolve()
sdk = release / "SDK"
bin_dir = release / "Cutrans 0.49.app/Contents/MacOS"
desktop, host = bin_dir / "cutrans", bin_dir / "cutrans-headless"
proof = Path(os.environ["CUTRANS_PROOF_DIR"])
baseline = json.loads((proof / "baseline.json").read_text())
sys.path.insert(0, str(sdk))
from client import install_services, Client

def digest(data):
    return hashlib.sha256(data).hexdigest()

def hash_file(path):
    return digest(Path(path).read_bytes())

def pack(root):
    # Use the same sources for the diagnostic and regular packages.
    trace = root / "trace"
    trace.mkdir()
    for f in ("tide.c", "tide.h", "plugin.json"):
        shutil.copyfile(f, trace/f)
    (trace/"plugin.c").write_text("#define TIDE_TRACE\n" + Path("plugin.c").read_text())
    command = [sys.executable, "-B", sdk/"pack.py"]
    subprocess.run(command + [sdk/"deps/ct.media", root/"media.cti"], check=True)
    for directory, name in ((trace, "trace"), (Path.cwd(), "course")):
        subprocess.run(command + [directory, root/(name+".cti"), "--lib", sdk/"deps/ct.media"], check=True)
    subprocess.run(["cc", "-std=c11", "-O2", "tide_cli.c", "tide.c", "-o", root/"tide"], check=True)

def prepare(c, root, package):
    for stem in ("media", package):
        c.call("install", path=str(root/(stem+".cti")))
    c.call("env.create", environment="Tide")
    space = c.call("open", environment="Tide")["space"]
    assert c.call("create", space=space, plugin="course.tide")["id"] == 1
    return space

def edit(c, space, key, value):
    revision = c.call("read", space=space, id=1)["revision"]
    return c.call("patch", space=space, id=1, revision=revision,
                  patches=[dict(op="replace", path="/"+key, value=value)])["revision"]

def observe(c, space, spin, n, kind, target=1):
    expected = next(r["sha256"] for r in baseline["runs"]
                    if r["spin"] == spin and r["steps"] == n)
    started = time.monotonic()
    o = c.call("observe", space=space, id=target, request=dict(t=n/30, width=240, height=144),
               delivery=dict(encoding="rgba"), stats=True)
    elapsed = (time.monotonic()-started)*1000
    raw = base64.b64decode(o["rgba"])
    assert len(raw) == 138240 and digest(raw) == expected, (kind, spin, n, digest(raw), expected)
    assert o["stats"]["renders"] == 1
    if o["frame"]:
        c.call("frame.release", space=space, frame=o["frame"])
    return dict(test=kind, id=target, spin=spin, steps=n, revision=o["revision"],
                sha256=expected, mcp_ms=round(elapsed,3))

def cli_cost(root):
    runs = []
    expected = next(r["sha256"] for r in baseline["runs"] if r["steps"] == 900)
    for _ in range(9):
        start = time.monotonic()
        result = subprocess.run([root/"tide","91","112","900"],check=True,capture_output=True)
        runs.append(dict(cli_ms=round((time.monotonic()-start)*1000,3),compute_ms=float(result.stderr)))
        assert digest(result.stdout) == expected
    return {k:statistics.median(r[k] for r in runs) for k in ("cli_ms","compute_ms")}

def bench(root):
    results = []
    home = root/"bench"
    install_services(host, home, sdk.parent / "Plugins")
    with (root/"trace.log").open("wb") as trace:
        old = os.dup(2)
        try:
            os.dup2(trace.fileno(), 2)
            with Client(host, home=home, mode="isolated") as c:
                space = prepare(c, root, "trace")
                for kind, n in [("first",0), ("one_step",1), ("advance",30), ("advance",60),
                                ("jump",180), ("reverse",120), ("reverse",90), ("advance",150), ("jump",600)]:
                    results.append(observe(c,space,112,n,kind))
                edit(c,space,"note","A")
                results.append(observe(c,space,112,900,"unrelated_note"))
                rev = edit(c,space,"spin",65)
                for n in (180,240,600):
                    results.append(observe(c,space,65,n,"changed_spin"))
                c.call("undo",space=space,revision=rev)
                for n in (210,240,300,900):
                    results.append(observe(c,space,112,n,"after_undo"))
                c.call("env.flush",space=space)
            with Client(host,home=home,mode="isolated") as c:
                space = c.call("open",environment="Tide")["space"]
                assert c.call("read",space=space,id=1)["value"] == {"spin":112,"seed":91,"note":"A"}
                results.append(observe(c,space,112,900,"cold_reopen"))
                for _ in range(9):
                    # Identical content, separate history per composition. Exclude creation time.
                    fresh = c.call("create",space=space,plugin="course.tide")["id"]
                    partial = c.call("create",space=space,plugin="course.tide")["id"]
                    results.append(observe(c,space,112,900,"full",fresh))
                    results.append(observe(c,space,112,600,"prepare_partial",partial))
                    results.append(observe(c,space,112,900,"partial",partial))
                    results.append(observe(c,space,112,900,"warm_repeat",partial))
        finally:
            os.dup2(old,2)
            os.close(old)
    lines = [l.split() for l in (root/"trace.log").read_text().splitlines() if l.startswith("TIDE ")]
    assert len(lines) == len(results), (lines, results)
    for row, line in zip(results,lines):
        _,seed,spin,n,found,w,h,size,ms = line
        assert [int(v) for v in (seed,spin,n,w,h)] == [91,row["spin"],row["steps"],240,144]
        row.update(restore=int(found),computed=int(n)-int(found),compute_ms=float(ms))
    print([(r["test"],r["steps"],r["restore"]) for r in results[:18]],flush=True)
    assert [r["restore"] for r in results[:18]] == [
        0,0,0,30,60,60,60,120,180,600,0,180,240,150,210,240,900,0]
    # These are evidence of reuse in this test, not a promise about retention.
    assert [r["restore"] for r in results[18:]] == [0,0,600,900]*9
    medians = {kind:{key:statistics.median(r[key] for r in results if r["test"] == kind)
                     for key in ("compute_ms","mcp_ms")}
               for kind in ("full","partial","warm_repeat")}
    return dict(all_match=True, state_bytes=int(size), calls=results,
                medians_900=medians, cli_median_900=cli_cost(root))

def wait_for(probe, timeout=5):
    end = time.monotonic()+timeout
    while time.monotonic() < end:
        answer = probe()
        if answer:
            return answer
        time.sleep(.025)
    raise TimeoutError(probe)

def verify_stage(c,space,root,seed,revision):
    def frame():
        return next((v for v in c.call("frame.list",space=space)["frames"]
                     if v["desktop"] and v["revision"] == revision and v["request"]["t"] == 6),None)
    f = wait_for(frame)
    available_at = time.monotonic()
    path = root/("image%d.rgba"%revision)
    t = time.monotonic()
    retrieved = c.call("frame.get",space=space,frame=f["frame"],delivery=dict(encoding="file",path=str(path)))
    actual = path.read_bytes()
    elapsed = round((time.monotonic()-t)*1000,3)
    if retrieved["frame"]:
        c.call("frame.release",space=space,frame=retrieved["frame"])
    w,h=f["width"],f["height"]
    raw = subprocess.run([root/"tide",str(seed),"65","180"],check=True,capture_output=True).stdout
    # Compare all physical pixels from the displayed surface with the CLI image.
    lines = []
    for y in range(144):
        row = raw[y*960:y*960+960]
        lines.append(b"".join(row[4*i:4*i+4] for i in (x*240//w for x in range(w))))
    expected = b"".join(lines[y*144//h] for y in range(h))
    assert actual == expected, (digest(actual),digest(expected),w,h)
    return dict(seed=seed,frame=f,rgba_sha=digest(actual),cli_sha=digest(raw),available_at=available_at,
                exact_match=True,get_and_read_ms=elapsed)

def gui(root):
    home = root/"gui"
    install_services(host, home, sdk.parent / "Plugins")
    with Client(host,home=home,mode="isolated") as c:
        space = prepare(c,root,"course")
        first = observe(c,space,112,180,"release_initial")
        saved = c.call("env.flush",space=space)
        assert not saved["pending"] and not saved["error"]
    base = [desktop, "--studio", "--silent", "--environment", "Tide"]
    env = dict(os.environ,CUTRANS_HOME=str(home))
    seek = "id:transport/seek;type:6;key:enter;live:0.3"
    actions = ("id:composition/1;id:tab/inspector;id:field/spin;chord:cmd+a;type:65;key:enter;"
               f"snap:{root}/inspector.png;id:tab/stage;{seek};targets:{root}/ready.json;live:2.5;"
               f"snap:{root}/edited.png;id:studio/undo;live:0.3;targets:{root}/undo.json;live:1.5")
    proc = subprocess.Popen(base+[f"--nanoui-snapshot={root}/undo.png","--nanoui-script="+actions],
                            stdout=subprocess.PIPE,env=env)
    stages = []
    try:
        wait_for((root/"ready.json").exists,timeout=12)
        with Client(host,home=home,mode="attach") as c:
            spaces = c.call("env.list")["spaces"]
            space = next(s["space"] for s in spaces if s["environment"]=="Tide")
            read = lambda: c.call("read",space=space,id=1)
            before = read()
            assert before["value"]["spin"] == 65 and before["value"]["seed"] == 91
            c.call("frame.watch",space=space,enabled=True)
            stages.append(verify_stage(c,space,root,91,before["revision"]))
            start = time.monotonic()
            rev = edit(c,space,"seed",92)
            stages.append(verify_stage(c,space,root,92,rev))
            read_patch_to_desktop_ms = round((stages[-1]["available_at"]-start)*1000,3)
            wait_for((root/"undo.json").exists)
            undo = read()
            assert undo["value"] == before["value"] and undo["revision"]>rev
            stages.append(verify_stage(c,space,root,91,undo["revision"]))
            for stage in stages:
                stage.pop("available_at")
            c.call("frame.watch",space=space,enabled=False)
            assert stages[0]["rgba_sha"] == stages[-1]["rgba_sha"] != stages[1]["rgba_sha"]
            flushed = c.call("env.flush",space=space)
            assert flushed["savedRevision"] == undo["revision"] and not flushed["error"]
    finally:
        stdout = proc.communicate(timeout=15)[0]
    assert proc.returncode == 0,stdout
    state = json.loads(stdout)
    assert state["id"] == 1 and state["time"] == 6 and state["revision"] == undo["revision"]
    reopened = subprocess.run(base+[f"--nanoui-snapshot={root}/reopen.png",
                             f"--nanoui-script=id:composition/1;{seek};id:tab/inspector;targets:{root}/check.json;id:tab/stage;live:0.3",
                             "--nanoui-dark"],env=env,check=True,stdout=subprocess.PIPE,timeout=20)
    fields = {v["id"]:v["value"] for v in json.loads((root/"check.json").read_text())
              if v["id"] in ("field/seed","field/spin")}
    assert fields == {"field/seed":"91","field/spin":"65"},fields
    with Client(host,home=home,mode="isolated") as c:
        space = c.call("open",environment="Tide")["space"]
        assert c.call("read",space=space,id=1)["value"] == before["value"]
        after = observe(c,space,65,180,"release_reopen")
    for name in ("inspector","edited","undo","reopen"):
        shutil.copyfile(root/(name+".png"),proof/(name+".png"))
    return dict(first_mcp=first,gui_spin_read_by_mcp=before,stage_frames=stages,
                mcp_seed_revision=rev,gui_undo_read_by_mcp=undo,saved=flushed,
                read_patch_to_desktop_ms=read_patch_to_desktop_ms,
                desktop_reopen=fields,reopen_summary=json.loads(reopened.stdout),reopen_mcp=after)

def main():
    assert all(hash_file(k)==v for k,v in baseline["files"].items())
    meta = dict(host=hash_file(host),desktop=hash_file(desktop),sdk=hash_file(release/"Cutrans-SDK-0.49.zip"),
                build=release.name,baseline=hash_file(proof/"baseline.json"),
                lines={k:len(Path(k).read_text().splitlines()) for k in
                       (*baseline["files"],"plugin.c","plugin.json","integration.py")},kernel_lines_changed=0)
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        root = Path(tmp)
        pack(root)
        meta["packages"] = {f.name:hash_file(f) for f in root.glob("*.cti")}
        meta["mcp"] = bench(root)
        meta["gui"] = gui(root)
    (proof/"integration.json").write_text(json.dumps(meta,indent=2,ensure_ascii=False))
    print(meta["build"],"ok",meta["mcp"]["medians_900"],meta["gui"]["desktop_reopen"])

if __name__ == "__main__":
    main()
