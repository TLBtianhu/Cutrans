"""Run the crystal section concurrency probe with the public SDK and app."""
import contextlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

SDK = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(SDK))
from client import install_services, Client, ToolError

SRC = Path(__file__).resolve().parent
MAC = SDK.parent / "Cutrans 0.49.app/Contents/MacOS"
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])
ENV = "晶种实验"

def prepare(work):
    home = work / "profile"
    home.mkdir()
    os.environ.update(HOME=str(home), CUTRANS_HOME=str(home), TMPDIR=str(work))
    install_services(MAC / 'cutrans-headless', home, SDK.parent / "Plugins")
    with Client(MAC / "cutrans-headless", home=home, mode="isolated") as c:
        for name, extra in [("quartz.core", []), ("quartz.scan", ["--lib", SRC / "quartz.core"])]:
            package = work / (name + ".cti")
            subprocess.run([sys.executable, "-B", SDK / "pack.py", SRC / name, package, *extra],
                           check=True, cwd=work)
            c.call("install", path=str(package))
        c.call("env.create", environment=ENV)
        s = c.call("open", environment=ENV)["space"]
        seed = c.call("create", space=s, plugin="quartz.core")["id"]
        scan = c.call("create", space=s, plugin="quartz.scan", values={"record": seed})["id"]
        assert c.call("observe", space=s, id=scan, request={"t": 2})["value"]["age"] == 4
        c.call("env.flush", space=s)
    return seed, scan

def desktop(work, seed, scan):
    targets = work / "ready.json"
    trace = work / "stderr.log"
    shot = PROOF / "section.png"
    script = ";".join(["resize:1040x740", f"id:composition/{scan}", "id:tab/inspector",
                       f"targets:{targets}", "live:2.0", "id:field/heated", "live:0.5",
                       "id:tab/stage", "live:0.6", f"snap:{shot}", "live:20"])
    cmd = [MAC / "cutrans", "--studio", "--silent", "--environment", ENV, "--nanoui-dark",
           f"--nanoui-script={script}", f"--nanoui-snapshot={work / 'final.png'}"]
    with trace.open("wb") as log, subprocess.Popen(cmd, cwd=work, stderr=log) as gui:
        try:
            report = verify(gui, trace, targets, seed, scan)
            assert gui.wait(timeout=12) == 0
            assert shot.is_file() and shot.stat().st_size > 0
            (PROOF / "quartz.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        except BaseException:
            print(trace.read_text()[-1500:])
            if gui.poll() is None:
                gui.terminate()
            raise

def verify(gui, trace, targets, seed, scan):
    def wait_for(predicate, seconds=10):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline and gui.poll() is None:
            result = predicate()
            if result:
                return result
            time.sleep(0.01)
        raise RuntimeError(f"桌面未按期响应，退出状态 {gui.poll()}")

    def marks(event):
        return [int(t) for t in re.findall(r"QUARTZ " + event + r" (\d+)\n", trace.read_text())]

    wait_for(targets.exists)
    assert "field/heated" in targets.read_text(), targets.read_text()[:2000]
    with contextlib.ExitStack() as stack:
        a, b, c = [stack.enter_context(Client(MAC / "cutrans-headless", mode="attach"))
                   for i in range(3)]
        pool = stack.enter_context(ThreadPoolExecutor(1))
        spaces = [conn.call("env.list")["spaces"] for conn in (a, b, c)]
        assert spaces[0] == spaces[1] == spaces[2] and len(spaces[0]) == 1
        s = spaces[0][0]["space"]
        assert spaces[0][0]["environment"] == ENV
        slot = dict(space=s, observer="lapidary", viewId="facet")
        target = dict(space=s, id=scan)

        def read():
            return c.call("read", **target)

        def start(index):
            f = pool.submit(a.call, "nav.enter", **slot, id=scan, path="/record", request={"position":{"t": 2}})
            wait_for(lambda: f.done() or len(marks("begin")) > index)
            if f.done():
                raise AssertionError(f"未捕获定位开始 {f.result()}")
            return f

        def change(key, value):
            before = b.call("read", **target)
            t = time.time_ns()
            applied = b.call("patch", **target, revision=before["revision"],
                             patches=[dict(op="replace", path="/" + key, value=value)])
            u = time.time_ns()
            result = read()
            v = time.time_ns()
            assert result["value"][key] == value
            assert result["revision"] >= applied["revision"] > before["revision"]
            return dict(start=t, committed=u, observed=v, read=result, revision=applied["revision"])

        report = dict(space=s, desktop=gui.pid, clients=[client.process.pid for client in (a,b,c)])
        initial = read()
        assert initial["value"]["heated"] is False
        first = start(0)
        report["bands"] = change("bands", 14)
        def heated():
            current = read()
            if current["value"]["heated"]:
                return dict(observed=time.time_ns(), read=current)
        report["gui"] = wait_for(heated, 4.5)
        report["enter"] = first.result(timeout=7)
        assert report["gui"]["read"]["revision"] == initial["revision"] + 2
        assert report["gui"]["read"]["value"]["bands"] == 14
        assert report["enter"]["id"] == seed and report["enter"]["position"]["t"] == 4
        assert a.call("nav.back", **slot)["position"]["t"] == 2
        second = start(1)
        report["ramp"] = change("ramp", 1)
        try:
            unexpected = second.result(timeout=7)
        except ToolError as error:
            report["conflict"] = error.payload
            assert error.payload["err"] == "StaleInput", error.payload
        else:
            raise AssertionError(unexpected)
        report["state"] = a.call("nav.state", **slot)
        assert report["state"]["depth"] == 0
        report["new"] = start(2).result(timeout=7)
        report["projection"] = c.call("observe", **target, request={"t": 2}, stats=True)
        assert report["new"]["position"]["t"] == report["projection"]["value"]["age"] == 6
        assert report["projection"]["value"]["bands"] == 14
        assert report["projection"]["value"]["heated"]
        assert report["projection"]["stats"]["samples"][0]["request"]["t"] == 6
        report["reverse"] = a.call("nav.back", **slot, request={"sync": True, "position":{"t": 12}})
        assert report["reverse"]["id"] == scan and report["reverse"]["position"]["t"] == 3
        status = c.call("env.flush", space=s)
        assert status["savedRevision"] == status["revision"] == initial["revision"] + 3
        report["status"] = status
        begins, ends = marks("begin"), marks("end")
        assert len(begins) == len(ends) == 4
        report["callbacks"] = [dict(begin=x, end=y, duration=(y-x)/1e9) for x,y in zip(begins, ends)]
        assert all(4.98 <= row["duration"] < 6 for row in report["callbacks"])
        assert begins[0] < report["bands"]["start"] < report["bands"]["observed"] < ends[0]
        assert begins[0] < report["gui"]["observed"] < ends[0]
        assert begins[1] < report["ramp"]["start"] < report["ramp"]["observed"] < ends[1]
        report["readbackSeconds"] = {name: (report[name]["observed"] - begins[index]) / 1e9
                                     for name, index in [("bands", 0), ("gui", 0), ("ramp", 1)]}
        print(report["callbacks"], report["readbackSeconds"], report["conflict"])
        return report

if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        work = Path(tmp)
        desktop(work, *prepare(work))
