"""Check which composition receives an edit immediately after a sidebar switch."""
import argparse
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import disk
from navigation import navigation_concurrency as slow

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tools"))
from freeze import app, binary, check_delivery, headless, release, save, sha


ENV = "切换目标"


def run_window(command, work, env):
    markers, errors = [], []
    with subprocess.Popen(command, env=env, cwd=work, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as p:
        try:
            # The locator writes markers from its own thread. Compare their
            # timestamps to the UI's target snapshots in the same clock domain.
            while select.select([p.stderr], [], [], 15)[0]:
                line = p.stderr.readline()
                if not line:
                    break
                if line.startswith("locate "):
                    markers.append((line.strip(), time.time_ns()))
                else:
                    errors.append(line.strip())
            assert p.wait(timeout=10) == 0, errors[-6:]
            return json.load(p.stdout), markers
        finally:
            if p.poll() is None:
                p.kill()


def controls(path):
    items = json.loads(path.read_bytes())
    return dict(selected=[r["id"] for r in items if r["id"].startswith("composition/") and r["selected"]],
                cancel=any(r["id"] == "navigation/cancel" for r in items),
                offset=[r["value"] for r in items if r["id"] == "field/offset"])


def exercise(base, work, pending, second_window):
    from client import Client, install_services

    desktop, host = (base / app / name for name in (binary, headless))
    home = work / "home"
    env = dict(os.environ, CUTRANS_HOME=str(home), HOME=str(work),
               CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/")
    env.pop("CUTRANS_RUNTIME", None)
    install_services(host, home, base / "Plugins", env=env)

    def connect():
        client = Client(host, mode="isolated")
        client.env = env
        return client

    with connect() as c:
        slow.install(base / "SDK", c, work)
        c.call("env.create", environment=ENV)
        s = c.call("open", environment=ENV)["space"]

        def create(**values):
            entries = [{"$id": "item", "level": 0}, {"$id": "second", "level": 2}]
            return c.call("create", space=s, plugin=slow.PACKAGE, values=dict(entries=entries, **values))["id"]

        leaf = create()
        caller = create(source=leaf, offset=1)
        other = create(offset=1)
        initial = c.call("env.flush", space=s)["savedRevision"]
    folder = home / "Environments" / ENV
    before = disk.read(folder)["comps"]
    markers = {}

    def snapshot(name):
        markers[name] = work / (name + ".json")
        return f"targets:{markers[name]}"

    steps = ["id:tab/inspector"]
    if pending:
        steps += ["id:source/source", "live:0.1"]
    steps.append(snapshot("before"))
    if second_window:
        steps += ["id:studio/newWindow", snapshot("newWindow")]
    steps += [f"id:composition/{other}", snapshot("clicked"), "id:tab/inspector", snapshot("inspector"),
              "id:field/offset", "type:5", "key:enter", snapshot("edited"), "live:2", snapshot("final")]
    state, events = run_window([desktop, "--studio", "--silent", "--environment", ENV, "--id", str(caller),
                                f"--nanoui-snapshot={work}/final.png", "--nanoui-script=" + ";".join(steps)],
                               work, env)
    # Read the CUTs before starting another process. A correct-looking UI
    # cannot excuse a write to the prior target or to the locator's source.
    after = disk.read(folder)
    with connect() as c:
        s = c.call("open", environment=ENV)["space"]
        values = {str(i): c.call("read", space=s, id=i)["value"] for i in (leaf, caller, other)}
        revision = c.call("state", space=s)["revision"]
    fields = {k: controls(path) for k, path in markers.items()}
    report = dict(caller=caller, target=other, controls=fields, windows=state["windowViews"],
                  message=state["message"], revision=revision, markers=[name for name, _ in events],
                  disk={k: after["comps"][k]["values"]["offset"] for k in (str(caller), str(other))},
                  mcp={k: values[k]["offset"] for k in (str(caller), str(other))})
    print(report, flush=True)
    assert report["markers"] == (["locate started", "locate finished"] if pending else []), events
    if pending:
        started, finished = (stamp for _, stamp in events)
        clicked, edited = (markers[k].stat().st_mtime_ns for k in ("clicked", "edited"))
        assert started < clicked <= edited < finished, (events, clicked, edited)
        report["timingMs"] = dict(click=(clicked-started)/1e6, edit=(edited-started)/1e6, end=(finished-started)/1e6)
    for name, row in fields.items():
        old = name in ("before", "newWindow")
        assert row["selected"] == [f"composition/{caller if old else other}"], (name, report)
        assert row["cancel"] == (old and pending), (name, report)
    assert fields["inspector"]["offset"] == ["1.00"]
    assert fields["edited"]["offset"] == fields["final"]["offset"] == ["5.00"]
    assert not state["message"] and state["id"] == other and state["depth"] == 0, state
    assert [(w["id"], w["depth"]) for w in report["windows"]] == (
        [(other, 0), (caller, 0)] if second_window else [(other, 0)]), state
    assert revision == initial + 1 == after["revision"] == state["revision"]
    before[str(other)]["values"]["offset"] = 5
    assert after["comps"] == before and values == {k: item["values"] for k, item in before.items()}, report
    return report


def suite(base):
    sys.path.insert(0, str(base / "SDK"))
    cases = {}
    for pending in (True, False):
        for second in (True, False):
            name = ("pending" if pending else "idle") + ("-window" if second else "-direct")
            with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
                cases[name] = exercise(base, Path(tmp), pending, second)
    return cases


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, default=release)
    base = parser.parse_args().release.resolve()
    seal = check_delivery(base)
    result = dict(version=seal["version"], desktop=seal["binary"], headless=seal["headless"],
                  archive=seal["archive"], script=sha(Path(__file__)), cases=suite(base))
    assert seal == check_delivery(base)
    dest = Path(os.environ["CUTRANS_PROOF_DIR"]) / "switch_target42.json"
    save(dest, result)
    print("PASS", dest)
