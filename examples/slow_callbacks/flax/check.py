"""Exercise the public SDK and a live silent desktop with an isolated home."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import os
import re
import subprocess
import sys
import time


HERE = Path(__file__).resolve().parent
SDK = Path(sys.argv[1]).resolve()
MAC = SDK.parent / "Cutrans 0.46.app/Contents/MacOS"
CLI = MAC / "cutrans-headless"
DESKTOP = MAC / "cutrans"
STRESS = "--cpu" in sys.argv[2:]
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"]) / ("cpu" if STRESS else "sleep")
PROOF.mkdir(exist_ok=True)
sys.path.insert(0, str(SDK))
from client import install_services, Client, ToolError

def now():
    return time.clock_gettime_ns(time.CLOCK_MONOTONIC)

def setup(tmp):
    home = tmp / "profile"
    home.mkdir()
    os.environ.update(HOME=str(home), CUTRANS_HOME=str(home / "flax"),
                      CFFIXED_USER_HOME=str(home), TMPDIR=str(tmp))
    package = tmp / "flax.cti"
    subprocess.run([sys.executable, "-B", SDK / "pack.py", HERE, package], check=True)
    rows = [{"$id": key, "name": title, "length": length, "warp": 0}
            for key, title, length in [("pine", "松针围巾", 160), ("tide", "潮汐门帘", 230),
                                      ("reed", "芦苇桌旗", 110), ("tea", "茶巾", 40)]]
    install_services(CLI, os.environ['CUTRANS_HOME'], SDK.parent / "Plugins")
    with Client(CLI, mode="isolated") as writer:
        writer.call("install", path=str(package))
        writer.call("env.create", environment="织室")
        space = writer.call("open", environment="织室")["space"]
        cid = writer.call("create", plugin="flax.warp", space=space, values={"runs": rows})["id"]
        writer.call("env.flush", space=space)
    return cid

def markers(log):
    return {f"{key}.{phase}": dict(wallNs=int(ns), threadNs=int(cpu), batches=int(batches))
            for key, phase, ns, cpu, batches in
            re.findall(r"FLAX (\w+) (begin|end) (\d+) (\d+) (\d+)\n", log.read_text())}


def wait_for(predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise TimeoutError("未在限时内观察到预期事件")
        time.sleep(.015)


def keyed(read):
    return {r["$id"]: [r["length"], r["warp"]] for r in read["value"]["runs"]}


def plan(conn, target, revision, key):
    try:
        result = conn.call("action", **target, revision=revision, name="plan",
                           args={"run": key, "stress": STRESS and key == "pine"})
        return {"revision": result["revision"]}
    except ToolError as e:
        return e.payload


def run_edits(log, cid):
    with ExitStack() as stack:
        connections = [stack.enter_context(Client(CLI, mode="attach")) for _ in range(4)]
        first, second, writer, observer = connections
        spaces = [c.call("env.list")["spaces"] for c in connections]
        assert all(items == spaces[0] and len(items) == 1 for items in spaces)
        space = spaces[0][0]["space"]
        target = {"id": cid, "space": space}
        before = observer.call("read", **target)
        rev = before["revision"]
        report = {"target": target, "initialRevision": rev, "initial": keyed(before),
                  "clients": dict(zip(["pine", "tide", "writer", "observer"],
                                      [c.process.pid for c in connections]))}
        assert keyed(before)["reed"] == [110, 0]
        with ThreadPoolExecutor(max_workers=2) as pool:
            good = pool.submit(plan, first, target, rev, "pine")
            bad = pool.submit(plan, second, target, rev, "tide")
            wait_for(lambda: {"pine.begin", "tide.begin"} <= markers(log).keys(), timeout=3)

            rows = before["value"]["runs"]
            rows.reverse()
            rows[0]["length"] = 43
            report["firstWriteNs"] = now()
            writer.call("write", **target, revision=rev, values={"runs": rows})
            after_reorder = observer.call("read", **target)
            report["sawReorderNs"] = now()
            assert list(keyed(after_reorder)) == ["tea", "reed", "tide", "pine"]
            assert keyed(after_reorder)["tea"] == [43, 0]
            report["reorderRevision"] = after_reorder["revision"]

            writer.call("patch", **target, revision=rev,
                        patches=[dict(op="replace", path="/runs/@tide/length", value=250)])
            def saw_gui():
                read = observer.call("read", **target)
                if keyed(read)["reed"] != [175, 0]:
                    return False
                report.update(sawGuiNs=now(), during=keyed(read), duringRevision=read["revision"])
                return True
            wait_for(saw_gui, timeout=4)
            assert report["during"] == {"tea": [43, 0], "reed": [175, 0],
                                         "tide": [250, 0], "pine": [160, 0]}
            assert report["duringRevision"] == rev + 3
            assert not good.done() and not bad.done()
            report["pine"] = good.result(timeout=7)
            report["tide"] = bad.result(timeout=7)
        final = observer.call("read", **target)
        saved = observer.call("env.flush", space=space)
        report.update(markers=markers(log), stress=STRESS, final=keyed(final), revision=final["revision"],
                      savedRevision=saved["savedRevision"])
        print(json.dumps(report, ensure_ascii=False), flush=True)
        return report


def desktop(tmp, cid):
    targets = tmp / "targets.json"
    log = tmp / "stderr"
    script = [f"id:composition/{cid}", "id:tab/inspector", "id:row/runs/@reed", f"targets:{targets}",
              "live:1.8", "id:field/runs/@reed/length", "type:175", "key:enter",
              "live:0.25", f"snap:{PROOF / 'during.png'}", "live:5.5"]
    cmd = [DESKTOP, "--studio", "--silent", "--environment", "织室",
           f"--nanoui-snapshot={PROOF / 'end.png'}", "--nanoui-script=" + ";".join(script)]
    with log.open("w") as stream:
        proc = subprocess.Popen(cmd, stderr=stream, stdout=subprocess.PIPE, text=True)
        try:
            wait_for(lambda: targets.exists() or proc.poll() is not None, timeout=15)
            assert targets.exists()
            report = run_edits(log, cid)
            output, _ = proc.communicate(timeout=15)
            assert proc.returncode == 0
            gui = json.loads(output)
            report["desktop"] = {k: gui[k] for k in ("id", "space", "selection", "revision")}
            return report
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait()
            print(log.read_text()[-2400:])


def verify(report, cid):
    times = report["markers"]
    for key in ["pine", "tide"]:
        start, finish = times[key + ".begin"], times[key + ".end"]
        begin, end = start["wallNs"], finish["wallNs"]
        if key == "pine" and STRESS:
            assert finish["batches"] > 0 and finish["threadNs"] > start["threadNs"]
        else:
            assert finish["batches"] == 0
        assert end - begin >= 5_000_000_000
        assert begin < report["firstWriteNs"] < report["sawReorderNs"] < report["sawGuiNs"] < end
    assert report["pine"]["revision"] == report["revision"] == report["initialRevision"] + 4
    assert report["tide"]["err"] == "StaleInput"
    assert "/runs/@tide/length" in report["tide"]["message"]
    assert report["revision"] == report["savedRevision"] == report["desktop"]["revision"]
    assert report["desktop"]["selection"] == ["reed"]
    assert report["desktop"]["space"] == report["target"]["space"]
    assert report["final"] == {**report["during"], "pine": [160, 206]}
    with Client(CLI, mode="isolated") as client:
        space = client.call("open", environment="织室")["space"]
        opened = client.call("read", space=space, id=cid)
        assert keyed(opened) == report["final"] and opened["revision"] == report["revision"]
        report["reopened"] = keyed(opened)
        result = client.call("observe", space=space, id=cid)
        assert result["format"] == "flax.cutlist"
        assert [r["$id"] for r in result["value"]] == ["tea", "reed", "tide", "pine"]
        assert [r["$id"] for r in result["value"] if r["matchesEstimate"]] == ["pine"]
    (PROOF / "flax.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    with TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as directory:
        tmp = Path(directory)
        cid = setup(tmp)
        verify(desktop(tmp, cid), cid)
