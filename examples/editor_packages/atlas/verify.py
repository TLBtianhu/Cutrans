"""在独立目录重建三个包，检验纸鸢星群的桌面操作和整进程恢复。"""
import argparse
import base64
from contextlib import contextmanager
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

SRC = Path(__file__).resolve().parent
WORK = "纸鸢"
ED = "atlas.chart/map"
STARS = [
    {"$id": k, "name": n, "x": x, "y": y, "flux": f}
    for k, n, x, y, f in [
        ("east", "翼", 72, 9, 9),
        ("left", "翼", 44, 17, 6),
        ("hub", "缆", 56, 33, 8),
        ("right", "尾", 80, 27, 5),
        ("back", "扣", 74, 15, 2),
        ("tie", "结", 59, 29, 4),
        ("bow", "弓", 47, 44, 5),
        ("loop", "环", 29, 39, 4),
        ("tail", "穗", 16, 51, 3),
    ]
]


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def prepare(release, tmp, proof):
    global Client, ToolError, host, desktop, home
    host = release / "Cutrans 0.49.app/Contents/MacOS/cutrans-headless"
    desktop = host.with_name("cutrans")
    sdk = release / "SDK"
    sys.path.insert(0, str(sdk))
    from client import Client, ToolError, install_services
    proof["sha256"] = {str(p.relative_to(release)): digest(p)
                       for p in (desktop, host, sdk / "client.py")}
    archives = {}
    for package in ("atlas.stars", "atlas.scope", "atlas.chart"):
        archive = tmp / (package + ".cti")
        args = ["python3", "-B", sdk / "pack.py", SRC / package, archive]
        if package == "atlas.chart":
            args.extend(["--lib", SRC / "atlas.stars", "--lib", SRC / "atlas.scope"])
        subprocess.run(args, cwd=tmp, check=True)
        archives[package] = archive
    home = tmp / "user"
    proof["services"] = install_services(host, home, release / "Plugins", services=["gui", "mcp"])
    proof["compiled"] = {name: digest(archive) for name, archive in archives.items()}
    with Client(host, home=home, mode="isolated") as c:
        for name, archive in archives.items():
            assert c.call("install", path=str(archive))["name"] == name
        c.call("env.create", environment=WORK)
        s = c.call("open", environment=WORK)["space"]
        i = c.call("create", space=s, plugin="atlas.stars", title="纸鸢座", values={"stars": STARS})["id"]
        proof["initial"] = c.call("env.flush", space=s)
        assert proof["initial"]["savedRevision"] == proof["initial"]["revision"]
        proof["projection"] = c.call("observe", space=s, id=i)["value"]
        total = sum(star["flux"] for star in STARS)
        assert proof["projection"]["flux"] == total
        for axis in ("x", "y"):
            expected = sum(star["flux"] * star[axis] for star in STARS) / total
            assert math.isclose(proof["projection"][axis], expected)
    return i, archives


def launch(tmp, name, script, *, dark=False):
    args = [desktop, "--studio", "--silent", "--environment", WORK,
            f"--nanoui-snapshot={tmp / (name + '.png')}",
            f"--nanoui-script={script}"]
    if dark:
        args.append("--nanoui-dark")
    return subprocess.Popen(args, cwd=tmp, env=dict(os.environ, CUTRANS_HOME=str(home)),
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def finish(process):
    try:
        out, err = process.communicate(timeout=35)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
        raise
    if process.returncode != 0:
        raise RuntimeError(f"NanoUI 退出码 {process.returncode}，{err[-2000:]} {out[-500:]}")
    return out


def targets(path):
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        try:
            return {row["id"]: row for row in json.loads(path.read_bytes())}
        except (FileNotFoundError, json.JSONDecodeError):
            time.sleep(0.04)
    raise TimeoutError(path)


def check_surface(rows):
    assert not any(name.startswith("transport/") for name in rows)
    stage = rows["image/stage"]
    assert stage["available"] and stage["label"] == ED, stage
    return stage


def point(camera, star, width, height):
    step = min(width / 100, height / 60) * camera["zoom"]
    return [width / 2 + (star["x"] - camera["x"]) * step,
            height / 2 + (star["y"] - camera["y"]) * step]


def settings(c, key):
    v = c.call("state", **key)["view"]
    assert v["editor"] == ED
    return v["settings"]


def observe(c, key, i, expected, width=800, height=480):
    shot = c.call("observe", **key, id=i, editor=ED, request={"width": width, "height": height},
                  delivery={"encoding": "none"})
    assert shot["view"] == expected, shot["view"]
    assert "t" not in shot["request"] and "t" not in shot["request"].get("position", {})
    assert shot["pointer"] and not shot["preview"]
    return shot


def at_star(shot, star, expected):
    target = next(t for t in shot["targets"] if t["key"] == star["$id"])
    assert target["action"] == expected["tool"] and target["value"] == star["flux"]
    center = [target["x"] + target["w"] / 2, target["y"] + target["h"] / 2]
    calc = point(expected["camera"], star, shot["sourceWidth"], shot["sourceHeight"])
    assert all(abs(a - b) < 1e-6 for a, b in zip(center, calc)), (center, calc)
    return center


def check_document(c, key, expected):
    assert settings(c, key) == expected
    d = c.call("view.read", **key)["document"]
    assert d["editor"] == ED
    assert d["focus"] == {"path": "/stars", "keys": [expected["star"]]}
    assert d["states"]["sky"] == {"type": "atlas.scope/field", "value": expected["camera"]}
    assert d["editors"][ED] == {k: expected[k] for k in ("tool", "lines")}
    assert not d["position"] and not d["trail"]
    return d


def check_work(c, s, i, proof):
    state = c.call("env.status", space=s)
    assert state["revision"] == state["savedRevision"] == proof["baseline"]
    assert not state["error"] and not state["pending"]
    assert c.call("observe", space=s, id=i)["value"] == proof["projection"]
    assert c.call("read", space=s, id=i)["value"] == {"stars": STARS}
    return state["revision"]


ROLES = ["author", "scout"]
FILES = ["draft", "survey"]
INITIAL = [
    dict(star="left", tool="move", lines=True, camera=dict(x=50, y=30, zoom=1)),
    dict(star="east", tool="move", lines=False, camera=dict(x=58, y=25, zoom=1.25)),
]
SAVED = [
    dict(star="left", tool="select", lines=True, camera=dict(x=51, y=28, zoom=1.1)),
    INITIAL[1],
]
TEXT = [
    dict(star="hub", tool="move", lines=False, camera=dict(x=54, y=26, zoom=1.375)),
    INITIAL[1],
]


def keys(space):
    return [dict(space=space, observer=r, viewId="stage") for r in ROLES]


def changes(c, a, b, i, proof):
    # 另一视图看到的始终是已交稿，提交只增加一次修订。
    s = a["space"]
    orig = proof["initial"]["revision"]
    for phase in ("cancel", "up"):
        shot = observe(c, b, i, INITIAL[1])
        x, y = at_star(shot, STARS[0], INITIAL[1])
        stroke = dict(b, observation=shot["observation"])
        c.call("pointer", **stroke, phase="down", x=x, y=y)
        drag = c.call("pointer", **stroke, phase="drag", x=x+30, y=y+20)
        assert "values" not in drag and drag["preview"]
        draft = c.call("observe", **b, id=i, preview=True)["value"]
        assert math.isclose(draft["x"], proof["projection"]["x"] + 27/46)
        assert math.isclose(draft["y"], proof["projection"]["y"] + 18/46)
        assert c.call("observe", **a, id=i)["value"] == proof["projection"]
        if phase == "cancel":
            assert c.call("pointer", **stroke, phase=phase)["cancelled"]
            assert c.call("env.status", space=s)["revision"] == orig
            assert c.call("observe", **b, id=i)["value"] == proof["projection"]
            continue
        committed = c.call("pointer", **stroke, phase=phase, x=x+30, y=y+20)
        assert committed["revision"] == orig + 1
        assert c.call("observe", **a, id=i)["value"] == draft
        assert c.call("read", space=s, id=i, path="/stars/@east/x")["value"] == 75
        assert c.call("read", space=s, id=i, path="/stars/@left/x")["value"] == 44
        c.call("undo", space=s, revision=committed["revision"])
        assert c.call("env.flush", space=s)["savedRevision"] == orig + 2
        proof["gesture"] = dict(cancelledAt=orig, committedAt=orig+1, undoAt=orig+2, committed=draft)
    proof["baseline"] = orig + 2
    check_work(c, s, i, proof)
    check_document(c, a, INITIAL[0])
    check_document(c, b, INITIAL[1])


def screen(c, key, i, expected, theme):
    # 仅使用桌面已显示的帧。检查它与同设置、同尺寸的独立 MCP 绘制逐字节一致。
    s = key["space"]
    star = next(row for row in STARS if row["$id"] == expected["star"])
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        rows = c.call("frame.list", space=s)["frames"]
        frame = next((r for r in rows if r["desktop"] and r["surface"] == "image/stage"
                      and r["observer"] == key["observer"] and r["viewId"] == key["viewId"]
                      and r["id"] == i and r["editor"] == ED), None)
        if frame:
            assert frame["appearance"] == theme and "t" not in frame["request"]
            targets = c.call("frame.targets", space=s, frame=frame["frame"])["targets"]
            target = next((r for r in targets if r["key"] == star["$id"]), None)
            if target and target["action"] == expected["tool"]:
                measured = dict(frame, targets=targets)
                center = at_star(measured, star, expected)
                break
        time.sleep(0.05)
    else:
        raise AssertionError(("桌面未呈现目标", key, expected, frame))
    request = {k: frame["request"][k] for k in ("width", "height", "scale")}
    desktop_rgba = c.call("frame.get", space=s, frame=frame["frame"], delivery={"encoding": "rgba"})["rgba"]
    mcp = c.call("observe", **key, id=i, editor=ED, request=request,
                 appearance=theme, delivery={"encoding": "rgba"})
    assert mcp["view"] == expected and mcp["rgba"] == desktop_rgba
    assert mcp["targets"] == targets
    return dict(observer=key["observer"], viewId=key["viewId"], theme=theme, request=request,
                selected=star["$id"], point=center, tool=expected["tool"],
                rgbaSHA256=sha256(base64.b64decode(desktop_rgba)).hexdigest(), desktopMatchesMCP=True)


@contextmanager
def window(tmp, name, script, proof, dark=False):
    process = launch(tmp, name, script, dark=dark)
    try:
        yield
    finally:
        report = json.loads(finish(process))
    assert report["revision"] == proof["baseline"] and report["selectionPath"] == "/stars", report
    assert not report["layoutIssue"] and report["observer"] == ROLES[0], report
    proof[name + "GUI"] = {k: report[k] for k in ("observer", "viewId", "selection", "revision", "id")}
    dest = Path(os.environ["CUTRANS_PROOF_DIR"]) / (name + ".png")
    dest.write_bytes((tmp / dest.name).read_bytes())
    proof["sha256"][dest.name] = digest(dest)


def first_desktop(tmp, i, proof):
    opening = f"resize:1280x740;id:composition/{i};live:0.4"
    finish(launch(tmp, "calibrate", f"{opening};targets:{tmp}/bounds"))
    image = check_surface(targets(tmp / "bounds"))
    p = image["pixels"]
    scale = image["deviceScale"]
    x, y = point(INITIAL[0]["camera"], STARS[1], p["w"], p["h"])
    x, y = round((p["x"] + x) / scale), round((p["y"] + y) / scale)

    def contains(box):
        return (box["x"] <= x * scale < box["x"] + box["w"] and
                box["y"] <= y * scale < box["y"] + box["h"])

    assert contains(image["visiblePixels"]) and not any(map(contains, image["occludedPixels"]))
    script = (f"{opening};targets:{tmp}/ready;live:3;id:studio/views;click:author · stage;"
              f"live:0.4;id:view/option/tool/move;at:{x},{y};live:0.4;targets:{tmp}/clicked;"
              f"live:7;targets:{tmp}/final")
    with window(tmp, "atlas-light", script, proof):
        targets(tmp / "ready")
        with Client(host, home=home, mode="attach") as c, Client(host, home=home, mode="attach") as guest:
            s = c.call("open", environment=WORK)["space"]
            a, b = keys(s)
            c.call("view.create", **a, id=i)
            c.call("view", **a, id=i, editor=ED, settings=dict(INITIAL[0], star="", tool="select"))
            c.call("view.create", **b, id=i)
            c.call("view", **b, id=i, editor=ED, settings=INITIAL[1])
            clicked = targets(tmp / "clicked")
            assert check_surface(clicked)["pixels"] == p
            assert clicked["view/option/tool/move"]["selected"]
            assert clicked["row/stars/@left"]["selected"]
            assert not clicked["row/stars/@east"]["selected"]
            assert guest.call("view.attach", **a)["connections"] >= 3
            for client in (guest, c):
                check_document(client, a, INITIAL[0])
            proof["desktopClick"] = dict(windowPoints=[x, y], stagePixels=p, scale=scale,
                                         selected=settings(guest, a)["star"], tool=settings(guest, a)["tool"])
            assert c.call("env.status", space=s)["revision"] == proof["initial"]["revision"]
            changes(c, a, b, i, proof)
            for key, name in zip((a, b), FILES):
                assert c.call("view.save", **key, name=name)["autosave"]
            items = [dict(observer=r, viewId="stage") for r in ROLES]
            c.call("view.remember", space=s, items=items)
            # 已绑定的视图继续编辑。用拖动画布改变中心，再用共享实例改变倍率。
            guest.call("view", **a, id=i, editor=ED, settings=dict(INITIAL[0], tool="pan"))
            shot = observe(guest, a, i, dict(INITIAL[0], tool="pan"))
            stroke = dict(a, observation=shot["observation"])
            guest.call("pointer", **stroke, phase="down", x=300, y=240)
            guest.call("pointer", **stroke, phase="up", x=292, y=256)
            assert settings(c, a)["camera"] == dict(x=51, y=28, zoom=1)
            token = guest.call("view.read", **a)["token"]
            guest.call("view.patch", **a, token=token, patches=[
                dict(op="replace", path="/states/sky/value/zoom", value=SAVED[0]["camera"]["zoom"]),
                dict(op="replace", path="/editors/atlas.chart~1map/tool", value=SAVED[0]["tool"])])
            c.call("frame.watch", space=s, enabled=True)
            proof["shared"] = screen(c, a, i, SAVED[0], "light")
            c.call("frame.watch", space=s, enabled=False)
            proof["savedViews"] = [check_document(c, k, v) for k, v in zip((a, b), SAVED)]
            c.call("view.flush")
            check_work(c, s, i, proof)
    rows = targets(tmp / "final")
    check_surface(rows)
    assert rows["view/option/tool/select"]["selected"]
    assert proof["atlas-lightGUI"]["selection"] == ["left"]


def restored(c, s, i, expected, proof):
    result = c.call("view.resume", space=s)
    assert not result["warnings"] and [r["name"] for r in result["views"]] == FILES, result
    for key, v in zip(keys(s), expected):
        check_document(c, key, v)
        shot = observe(c, key, i, v)
        selected = next(star for star in STARS if star["$id"] == v["star"])
        at_star(shot, selected, v)
    check_work(c, s, i, proof)
    return [r["observer"] for r in result["views"]]


def reopen(tmp, i, proof):
    views = [home / "Views" / (name + ".view") for name in FILES]
    saved = [json.loads(f.read_bytes()) for f in views]
    assert all(v["kind"] == "view" for v in saved) and len({v["uid"] for v in saved}) == len(views)
    assert [dict(v["entries"][v["active"]], environment=v["environment"]) for v in saved] == proof["savedViews"]
    with Client(host, home=home, mode="isolated") as c:
        space = c.call("open", environment=WORK)["space"]
        assert c.call("view.list", space=space)["views"] == []
        proof["afterExit"] = restored(c, space, i, SAVED, proof)
    # 仅此一次从进程外编辑普通文本，另一份文件保持原样。
    other = digest(views[1])
    file = json.loads(views[0].read_text(encoding="utf-8"))
    doc = file["entries"][file["active"]]
    doc["focus"]["keys"] = ["hub"]
    doc["states"]["sky"]["value"] = dict(x=54, y=26, zoom=1.375)
    doc["editors"][ED] = dict(lines=False, tool="move")
    views[0].write_text(json.dumps(file, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    proof["manualView"] = dict(doc, environment=file["environment"])
    script = (f"resize:1280x740;live:0.4;targets:{tmp}/ready2;live:3;id:studio/views;click:scout · stage;"
              f"live:0.5;targets:{tmp}/scout;live:3;id:studio/views;click:author · stage;"
              f"live:0.5;targets:{tmp}/author;live:3")
    with window(tmp, "atlas-dark", script, proof, dark=True):
        targets(tmp / "ready2")
        with Client(host, home=home, mode="attach") as c:
            s = c.call("open", environment=WORK)["space"]
            proof["afterTextEdit"] = restored(c, s, i, TEXT, proof)
            c.call("frame.watch", space=s, enabled=True)
            for idx in (1, 0):
                key = keys(s)[idx]
                expected = TEXT[idx]
                rows = targets(tmp / key["observer"])
                check_surface(rows)
                assert rows["row/stars/@" + expected["star"]]["selected"]
                assert rows["view/option/tool/" + expected["tool"]]["selected"]
                assert c.call("view.attach", **key)["connections"] >= 2
                proof["restored_" + key["observer"]] = screen(c, key, i, expected, "dark")
            c.call("frame.watch", space=s, enabled=False)
            check_work(c, s, i, proof)
            c.call("view.flush")
    assert proof["atlas-darkGUI"]["selection"] == ["hub"]
    assert digest(views[1]) == other


def without_editor(tmp, i, archives, proof):
    folder = home / "Environments" / WORK
    cut = folder / "Compositions" / f"{i}.cut"
    before = digest(cut)
    files = [home / "Views" / (name + ".view") for name in FILES]
    original = [digest(path) for path in files]
    with Client(host, home=home, mode="isolated") as c:
        c.call("uninstall", plugin="atlas.chart")
        c.call("uninstall", plugin="atlas.scope")
    with Client(host, home=home, mode="isolated") as c:
        s = c.call("open", environment=WORK)["space"]
        assert c.call("editors", space=s, id=i)["editors"] == []
        check_work(c, s, i, proof)
        export = tmp / "export"
        c.call("env.export", space=s, path=str(export), includePackages=True)
        included = [p.name for p in (export / "Packages").iterdir()]
        assert included == ["atlas.stars"] and not list(export.rglob("*.view"))
        degraded = c.call("view.resume", space=s)
        assert degraded["warnings"] and [r["name"] for r in degraded["views"]] == FILES, degraded
        for subject in (ED, "atlas.scope/field"):
            assert any(w["code"] == "MissingPackage" and w["subject"] == subject and w["preserved"]
                       for w in degraded["warnings"]), degraded
        proof["withoutEditor"] = dict(exported=included, warnings=degraded["warnings"],
                                      revision=check_work(c, s, i, proof), cutSHA256=before)
        c.call("view.flush")
    assert [digest(p) for p in files] == original and digest(cut) == before
    with Client(host, home=home, mode="isolated") as c:
        for name in ("atlas.scope", "atlas.chart"):
            assert c.call("install", path=str(archives[name]))["name"] == name
        s = c.call("open", environment=WORK)["space"]
        proof["afterReinstall"] = restored(c, s, i, TEXT, proof)
    assert digest(cut) == before


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, required=True)
    release = parser.parse_args().release.resolve()
    proof = {}
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as folder:
        tmp = Path(folder).resolve()
        os.environ.update(TMPDIR=str(tmp), ZIG_LOCAL_CACHE_DIR=str(tmp/"local"),
                          ZIG_GLOBAL_CACHE_DIR=str(tmp/"global"))
        i, archives = prepare(release, tmp, proof)
        first_desktop(tmp, i, proof)
        print("已核对桌面点选、MCP 共享、隔离、取消、提交、撤销和两份自动保存视图。")
        reopen(tmp, i, proof)
        print("已核对进程恢复、VIEW 文本改动、桌面挂接和逐像素对照。")
        without_editor(tmp, i, archives, proof)
        print("已核对移除、降级恢复、独立导出和重新安装。")
    path = Path(os.environ["CUTRANS_PROOF_DIR"]) / "atlas.json"
    path.write_text(json.dumps(proof, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(path)


if __name__ == "__main__":
    main()
