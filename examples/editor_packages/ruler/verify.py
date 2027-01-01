"""Exercise the published ABI from a clean profile. Run inside a registered task."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

source = Path(__file__).resolve().parent
release = Path(sys.argv[1]).resolve()
sdk = release / "SDK"
gui = release / "Cutrans 0.49.app" / "Contents" / "MacOS" / "cutrans"
headless = gui.with_name("cutrans-headless")
proof = Path(os.environ["CUTRANS_PROOF_DIR"])
sys.path.insert(0, str(sdk))
from client import Client, ToolError, install_services

names = ["harbor.beacon", "harbor.range", "harbor.trace", "harbor.cells", "harbor.desk"]
trace, cells, wide = "harbor.trace/pulse", "harbor.cells/levels", "harbor.cells/wide"
environment = "雾港"
saved = "灯塔"
identity = dict(observer="keeper", viewId="main")
report = {}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def pack(work):
    report["sha256"] = {p.name: digest(p) for p in (gui, headless, sdk / "client.py")}
    for name in names:
        manifest = json.loads((source / name / "plugin.json").read_text())
        command = [sys.executable, "-B", sdk / "pack.py", source / name, work / (name + ".cti")]
        for dep in manifest.get("requires", []):
            command.extend(["--lib", source / dep])
        subprocess.run(command, cwd=work, check=True, timeout=150)


def install(c, work, name):
    path = work / (name + ".cti")
    assert c.call("install", path=str(path))["name"] == name


def extent(offset, duration):
    return dict(type="harbor.range/sweep", value=dict(offset=offset, duration=duration))


watch = extent(-0.125, 9.125)
overview = extent(-5, 25)


def draw(c, key, i, editor):
    return c.call("observe", **key, id=i, editor=editor, request=dict(width=800, height=400, scale=2),
                  delivery={"encoding": "none"})


def stroke(c, key, i, editor, x, y, cancel=False):
    shot = draw(c, key, i, editor)
    assert shot["pointer"] and not shot["preview"] and shot["observation"] > 0
    assert shot["plot"] == dict(x=0, y=0, w=800, h=400, mapping="linear", a=-0.125, b=9), shot
    st = dict(key, observation=shot["observation"])
    assert "values" not in c.call("pointer", **st, phase="down", x=x, y=y)
    if cancel:
        c.call("pointer", **st, phase="drag", x=x, y=20)
        assert c.call("pointer", **st, phase="cancel")["cancelled"]
    else:
        return c.call("pointer", **st, phase="up", x=x, y=y)["revision"]


def projection(c, s, i, t):
    return c.call("observe", space=s, id=i, request={"t": t})["value"]["light"]


def setup(work, home):
    report["services"] = install_services(headless, home, release / "Plugins", services=["mcp", "canvas"])
    with Client(headless, home=home, mode="isolated") as c:
        for name in names:
            install(c, work, name)
        c.call("env.create", environment=environment)
        s = c.call("open", environment=environment)["space"]
        i = c.call("create", space=s, plugin=names[0], title="北堤灯")["id"]
        before = c.call("read", space=s, id=i)
        assert projection(c, s, i, 4) == 80
        key = dict(space=s, **identity)
        other = dict(space=s, observer="mate", viewId="main")
        c.call("view.create", **other, id=i)
        c.call("view.create", **key, id=i, states={"watch": watch, "overview": overview},
               position={"t": 3.5, "pier": "north"})
        c.call("view", **key, id=i, editor=cells, settings={"dense": True})
        c.call("view", **key, id=i, editor=trace)
        assert draw(c, other, i, trace)["view"]["window"] == extent(0, 8)["value"]
        assert draw(c, key, i, cells)["view"] == dict(window=watch["value"], dense=True)
        assert draw(c, key, i, wide)["view"]["window"] == overview["value"]
        times = []
        for x in (0, 400, 799):
            assert stroke(c, key, i, trace, x, 20) == before["revision"]
            pos = c.call("view.attach", **key)["position"]
            assert pos == dict(t=-0.125 + 9.125 * x / 800, pier="north"), pos
            times.append(pos["t"])
        stroke(c, key, i, cells, 300, 100, cancel=True)
        assert c.call("read", space=s, id=i) == before
        revision = stroke(c, key, i, cells, 300, 100)
        assert revision == before["revision"] + 1 and projection(c, s, i, 4) == 75
        c.call("undo", space=s, revision=revision)
        assert projection(c, s, i, 4) == 80
        c.call("view.update", **key, position=dict(t=3.5, pier="north"))
        c.call("view.save", **key, name=saved)
        c.call("view.remember", space=s, items=[identity])
        c.call("view.flush")
        status = c.call("env.flush", space=s)
        assert status["revision"] == status["savedRevision"] and not status["pending"] and not status["error"]
        report["mcp"] = dict(seekSeconds=times, seekRevision=before["revision"],
                             committedPower=75, restoredPower=80, postUndo=status["revision"])
        return i


def desktop(work, home, name, actions, dark=False):
    ready = work / (name + ".ready")
    script = ["resize:840x600", f"targets:{ready}", "live:1.5", "id:studio/views",
              "id:menu/mount/6-keeper-main", *actions]
    cmd = [gui, "--studio", "--silent", "--environment", environment,
           "--nanoui-snapshot=" + str(proof / (name + ".png")), "--nanoui-script=" + ";".join(script)]
    if dark:
        cmd.append("--nanoui-dark")
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True) as p:
        for _ in range(500):
            if ready.exists() or p.poll() is not None:
                break
            time.sleep(0.04)
        assert ready.exists()
        with Client(headless, home=home, mode="attach") as c:
            s = c.call("env.list")["spaces"][0]["space"]
            resumed = c.call("view.resume", space=s)
            assert len(resumed["views"]) == 1 and not resumed["warnings"], resumed
            key = dict(space=s, **identity)
            doc = c.call("view.read", **key)["document"]
            assert doc["states"]["watch"] == watch and doc["states"]["overview"] == overview
            assert doc["editors"][cells] == dict(dense=True)
            assert draw(c, key, doc["target"], trace)["view"]["window"] == watch["value"]
        stdout, _ = p.communicate(timeout=30)
        assert p.returncode == 0, stdout
    r = json.loads(stdout)
    assert not r["layoutIssue"] and not r["message"] and all(r[k] == v for k, v in identity.items()), r
    report[name] = {k: r[k] for k in ("observer", "viewId", "revision", "view", "time", "rulerFirst", "rulerSpan")}
    return r


def point(target, u, v):
    p, k = target["pixels"], target["deviceScale"]
    x, y = p["x"] + p["w"] * u, p["y"] + p["h"] * v

    def inside(rect):
        return rect["x"] <= x < rect["x"] + rect["w"] and rect["y"] <= y < rect["y"] + rect["h"]

    assert target["available"] and inside(target["visiblePixels"]) and not any(map(inside, target["occludedPixels"]))
    return f"at:{x/k:g},{y/k:g}"


def window_checks(work, home):
    paths = [work / (name + ".json") for name in ("trace", "cells", "wide")]
    r = desktop(work, home, "curve", [f"targets:{paths[0]}", "id:stage/next", f"targets:{paths[1]}",
                                    "id:stage/next", f"targets:{paths[2]}", "id:stage/previous", "id:stage/previous"])
    assert r["revision"] == report["mcp"]["postUndo"] and r["time"] == 3.5, r
    assert r["rulerFirst"] == -0.125 and r["rulerSpan"] == 9.125
    targets = []
    for path, editor, count in zip(paths, [trace, cells, wide], [0, 1, 1]):
        rows = json.loads(path.read_bytes())
        assert sum(row["id"] == "transport/ruler" for row in rows) == count
        controls = {row["id"]: row for row in rows}
        assert controls["image/stage"]["label"] == editor
        targets.append(controls)
    chart = targets[0]["image/stage"]
    ruler = targets[1]["transport/ruler"]
    assert "-0.125" in ruler["label"] and "-5" in targets[2]["transport/ruler"]["label"]
    report["external"] = [t.get("transport/ruler", {}).get("label") for t in targets]
    # Verify the shared horizontal mapping before probing the old 14-point gutter and both edges.
    plot = ruler["plot"]
    for item in (chart, targets[1]["image/stage"], ruler):
        p = item["plot"]
        assert (p["x"], p["w"], p["mapping"], p["a"], p["b"]) == (0, 840, "linear", -0.125, 9), p
    samples = [0, 14, 210, 420, 825, 839, 630]
    clicks = [step for x in samples for step in (point(ruler, x/840, 0.5), f"targets:{work / f'pick-{x}.json'}")]
    after = desktop(work, home, "samples", [point(chart, 0.5, 0.5), point(chart, 0.25, 0.05),
                     "id:stage/next", f"targets:{work / 'at-quarter.json'}", *clicks], dark=True)
    actual = next(t for t in json.loads((work / "at-quarter.json").read_bytes()) if t["id"] == "transport/ruler")
    report["quarter"] = actual["value"]
    report["rulerPixels"] = ruler["pixels"]
    report["rulerPlot"] = plot
    report["imagePixels"] = targets[1]["image/stage"]["pixels"]
    report["deviceScale"] = ruler["deviceScale"]
    report["rulerClicks"] = []
    for x in samples:
        row = next(t for t in json.loads((work / f"pick-{x}.json").read_bytes()) if t["id"] == "transport/ruler")
        linear = plot["a"] + (plot["b"] - plot["a"]) * (x - plot["x"]) / plot["w"]
        value = float(row["value"].split()[0])
        assert abs(value - linear) <= .000501, (x, linear, value)
        report["rulerClicks"].append(dict(x=x, fullWidthTime=linear, labelTime=value))
    assert actual["pixels"] == ruler["pixels"] and actual["value"].startswith("2.156")
    assert after["view"] == cells and after["revision"] == r["revision"] + 1
    assert after["time"] == report["rulerClicks"][-1]["fullWidthTime"] == 6.71875
    assert (after["rulerFirst"], after["rulerSpan"]) == (-0.125, 9.125)
    report["maxLabelError"] = max(abs(row["labelTime"] - row["fullWidthTime"]) for row in report["rulerClicks"])


def resume(c):
    s = c.call("open", environment=environment)["space"]
    result = c.call("view.resume", space=s)
    assert len(result["views"]) == 1 and not result["warnings"], result
    return dict(space=s, **identity)


def reopen(work, home, i):
    path = home / "Views" / (saved + ".view")
    cut = home / "Environments" / environment / "Compositions" / f"{i}.cut"
    report["cutSha256"] = digest(cut)
    saved_view = json.loads(path.read_bytes())
    assert saved_view["kind"] == "view" and saved_view["uid"]
    file = saved_view["entries"][saved_view["active"]]
    assert file["editor"] == cells and file["position"] == dict(t=report["samples"]["time"], pier="north")
    assert file["states"]["watch"] == watch and file["states"]["overview"] == overview
    assert file["editors"][cells] == {"dense": True} and file["editors"][trace] == {"guides": True}
    # With the desktop and attached clients gone, hand off the file through a text editor.
    updated = extent(1.375, 5.25)
    file["states"]["watch"] = updated
    file["position"]["t"] = 2.625
    file["editors"][trace]["guides"] = False
    path.write_text(json.dumps(saved_view, ensure_ascii=False, indent=2))
    with Client(headless, home=home, mode="isolated") as c:
        key = resume(c)
        s = key["space"]
        loaded = c.call("view.read", **key)
        assert loaded["entry"] == saved_view["active"]
        assert loaded["document"] == dict(file, environment=saved_view["environment"]), loaded
        assert draw(c, key, i, trace)["view"] == dict(window=updated["value"], guides=False)
        assert draw(c, key, i, cells)["view"] == dict(window=updated["value"], dense=True)
        assert draw(c, key, i, wide)["view"]["window"] == overview["value"]
        before = c.call("read", space=s, id=i)
        assert before["revision"] == report["samples"]["revision"]
        assert before["value"] == dict(peak=4.4375, fade=2.75, power=80)
        assert projection(c, s, i, 4.4375) == 80 and projection(c, s, i, 4) < 80
        export = work / "export"
        c.call("env.export", space=s, path=str(export), includePackages=True)
        assert [p.name for p in (export / "Packages").iterdir()] == [names[0]]
        assert not list(export.rglob("*.view"))
        assert json.loads(cut.read_bytes())["values"] == before["value"]
        report["export"] = dict(packages=[names[0]], views=0)
        change = dict(op="replace", path="/states/watch/value/offset", value=0.375)
        c.call("view.patch", **key, token=loaded["token"], patches=[change])
        try:
            c.call("view.patch", **key, token=loaded["token"], patches=[change])
        except ToolError as exc:
            assert exc.payload["err"] == "StaleView", exc
        else:
            raise AssertionError("旧 token 被接受")
        c.call("view.flush")
        assert c.call("read", space=s, id=i) == before
        report["editedText"] = dict(shared=updated["value"], independent=overview["value"], position=file["position"],
                                     edits=file["editors"], values=before["value"], stale="StaleView")

    # Drop the independent presentation packages in reverse dependency order.
    intact = digest(path)
    with Client(headless, home=home, mode="isolated") as c:
        for name in reversed(names[1:]):
            c.call("uninstall", plugin=name)
    with Client(headless, home=home, mode="isolated") as c:
        s = c.call("open", environment=environment)["space"]
        assert c.call("editors", space=s, id=i)["editors"] == []
        assert projection(c, s, i, 4.4375) == 80 and c.call("read", space=s, id=i) == before
        degraded = c.call("view.resume", space=s)
        assert all(any(name in w["subject"] and w["code"] == "MissingPackage" and w["preserved"]
                       for w in degraded["warnings"]) for name in names[1:]), degraded
        c.call("view.flush")
    assert digest(path) == intact

    # Verify each editor can run alone with just the target and the view type.
    report["standalone"] = []
    with Client(headless, home=home, mode="isolated") as c:
        install(c, work, names[1])
    for package, entries in [(names[2], [trace]), (names[3], [cells, wide])]:
        with Client(headless, home=home, mode="isolated") as c:
            install(c, work, package)
            s = c.call("open", environment=environment)["space"]
            available = c.call("editors", space=s, id=i)["editors"]
            assert available == entries, available
            key = dict(space=s, observer="pilot", viewId="sole")
            c.call("view.create", **key, id=i, states={"watch": watch, "overview": overview})
            for entry in entries:
                shot = draw(c, key, i, entry)
                assert shot["view"]["window"] == (overview if entry == wide else watch)["value"]
            report["standalone"].append(available)
        with Client(headless, home=home, mode="isolated") as c:
            c.call("uninstall", plugin=package)
    with Client(headless, home=home, mode="isolated") as c:
        for name in names[2:]:
            install(c, work, name)
        key = resume(c)
        assert draw(c, key, i, cells)["view"] == dict(window=extent(0.375, 5.25)["value"], dense=True)
        assert draw(c, key, i, trace)["view"]["guides"] is False
        assert c.call("read", space=key["space"], id=i) == before and projection(c, key["space"], i, 4.4375) == 80
        assert digest(cut) == report["cutSha256"] and digest(path) == intact
        report["removal"] = dict(warnings=degraded["warnings"], viewHashUnchanged=True, peakLight=80,
                                 revision=before["revision"], reinstalledOffset=0.375)


def main():
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as folder:
        work = Path(folder)
        home = work / "profile"
        os.environ["CUTRANS_HOME"] = str(home)
        pack(work)
        i = setup(work, home)
        window_checks(work, home)
        reopen(work, home, i)
        out = json.dumps(report, indent=2, ensure_ascii=False)
        (proof / "ruler.json").write_text(out + "\n")
        print(out)


if __name__ == "__main__":
    main()
