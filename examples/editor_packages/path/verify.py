"""从冻结发行目录打包三个独立插件，验证无时间的多层定位和进程恢复。"""
import base64
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
PACKAGES = ("paper.fold", "paper.lens", "paper.table")
EDITOR = "paper.table/print"
SHEET = "/folds/@a/sheet"
OTHER = "/folds/@b/sheet"
IDENTITY = dict(observer="printer", viewId="flower")
ENV = "折纸"
FILE = "iris"
ROOT_POS = dict(x=0.375, y=0.8125)
MID_POS = dict(x=0.375, y=0.625)
LEAF_POS = dict(x=0.25, y=0.625)
MOVED = dict(x=0.5, y=0.75)


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def settings(zoom, x, y, ink="蓝晒", grid=True):
    return dict(lens=dict(cx=x, cy=y, zoom=zoom), ink=ink, grid=grid)


ROOT = settings(1, 0.5, 0.5)
MID = settings(1.125, 0.5, 0.625, "朱印")
LEAF = settings(1.5, 0.375, 0.625, grid=False)


def build(sdk, work):
    for name in PACKAGES:
        args = [sys.executable, "-B", sdk / "pack.py", HERE / name, work / (name + ".cti")]
        if name == "paper.table":
            for lib in PACKAGES[:2]:
                args += ["--lib", HERE / lib]
        subprocess.run(args, cwd=work, check=True)


def create(c, s):
    def paper(title, x, y, *folds):
        return c.call("create", space=s, plugin="paper.fold", title=title,
                      values=dict(x=x, y=y, folds=list(folds)))["id"]

    def fold(key, axis, source):
        return {"$id": key, "name": "花瓣", "axis": axis, "sheet": source}

    leaf = paper("底纸", 0.25, 0.625)
    spare = paper("底纸", 0.625, 0.375)
    mid = paper("复印", 0.75, 0.5, fold("a", "左右", leaf), fold("b", "上下", leaf))
    root = paper("叠印", 0.5, 0.5, fold("a", "上下", mid))
    return root, mid, leaf, spare


def setup(c, work):
    for name in PACKAGES:
        installed = c.call("install", path=str(work / (name + ".cti")))
        assert installed["name"] == name
    c.call("env.create", environment=ENV)
    s = c.call("open", environment=ENV)["space"]
    ids = create(c, s)
    return dict(space=s, **IDENTITY), ids


def show(c, k, i):
    return c.call("observe", **k, id=i, editor=EDITOR,
                  request=dict(width=400, height=400))


def set_lens(c, k, i, view):
    c.call("view", **k, id=i, editor=EDITOR, settings=view)


def level(c, k, i, depth, pos, view):
    active = c.call("view.attach", **k)
    assert active["id"] == i and active["position"] == pos, active
    nav = c.call("nav.state", **k)
    assert nav["depth"] == depth, nav
    assert active["states"]["paper"] == dict(type="paper.lens/camera", value=view["lens"]), active
    shot = show(c, k, i)
    assert shot["view"] == view, shot["view"]
    assert shot["pointer"] and len(shot["targets"]) == 1
    return dict(id=i, depth=depth, position=pos, **view,
                png=sha256(base64.b64decode(shot["image"])).hexdigest())


def enter(c, k, ids):
    root, mid, leaf, _ = ids
    c.call("view.create", **k, id=root, position=ROOT_POS)
    set_lens(c, k, root, ROOT)
    root_level = level(c, k, root, 0, ROOT_POS, ROOT)
    first = c.call("nav.enter", **k, id=root, path=SHEET)
    assert first["id"] == mid and first["branch"] == "bottom" and first["position"] == MID_POS, first
    set_lens(c, k, mid, MID)
    mid_level = level(c, k, mid, 1, MID_POS, MID)
    second = c.call("nav.enter", **k, id=mid, path=SHEET)
    assert second["id"] == leaf and second["branch"] == "left" and second["position"] == LEAF_POS, second
    set_lens(c, k, leaf, LEAF)
    before = level(c, k, leaf, 2, LEAF_POS, LEAF)
    # 在实际图上移动定位圈。画幅 400，放大后纸宽 540，取景中心在 (0.375, 0.625)。
    shot = show(c, k, leaf)
    for phase in ("down", "up"):
        c.call("pointer", **k, observation=shot["observation"], phase=phase, x=267.5, y=267.5)
    moved = level(c, k, leaf, 2, MOVED, LEAF)
    assert moved["png"] != before["png"]
    return [moved, mid_level, root_level]


def remember(c, k):
    c.call("view.save", **k, name=FILE)
    c.call("view.remember", space=k["space"], items=[IDENTITY])
    c.call("view.flush")
    saved = c.call("env.flush", space=k["space"])
    assert saved["savedRevision"] == saved["revision"]
    return c.call("view.read", **k)["document"]


def resume(c):
    s = c.call("open", environment=ENV)["space"]
    reply = c.call("view.resume", space=s)
    return dict(space=s, **IDENTITY), reply


def alternatives(c, k, ids):
    root, mid, leaf, _ = ids
    alt = dict(k, viewId="side")
    c.call("view.create", **alt, id=mid, position=MID_POS)
    hit = c.call("nav.enter", **alt, id=mid, path=OTHER)
    assert hit["id"] == leaf and hit["branch"] == "bottom" and hit["position"] == dict(x=0.375, y=0.25), hit
    result = c.call("nav.back", **alt, request=dict(sync=True, position=MOVED))
    assert result["position"] == dict(x=0.5, y=0.875), result
    q = dict(position=dict(x=0.5, y=0.25))
    fork = c.call("nav.enter", **alt, id=mid, path=SHEET, request=q)
    assert fork["ambiguous"] and c.call("nav.state", **alt)["depth"] == 0, fork
    assert [h["branch"] for h in fork["positions"]] == ["left", "right"], fork
    chosen = c.call("nav.enter", **alt, id=mid, path=SHEET, revision=fork["revision"], request=dict(q, choice=1))
    assert chosen["branch"] == "right", chosen
    back = c.call("nav.back", **alt, request=dict(sync=True, position=MOVED))
    assert back["position"] == dict(x=0.75, y=0.75), back
    for query in (dict(position=LEAF_POS, branch="bottom"), dict(position=dict(t=5)),
                  dict(position=dict(x="0.3", y=0.2)), dict(position=dict(x=7, y=0.2))):
        assert not c.call("locate", space=k["space"], id=mid, path=SHEET, request=query)["positions"]
    c.call("view.close", **alt)
    return dict(other=hit["position"], otherReturn=result["position"], crease=fork["positions"],
                explicitChoiceReturn=back["position"])


def back(c, k, ids, sync):
    root, mid, leaf, _ = ids
    result = [level(c, k, leaf, 2, MOVED, LEAF)]
    for depth, i, pos, lens in [
        (1, mid, dict(x=0.25, y=0.75) if sync else MID_POS, MID),
        (0, root, dict(x=0.25, y=0.875) if sync else ROOT_POS, ROOT),
    ]:
        ans = c.call("nav.back", **k, request=dict(sync=sync))
        assert ans["linked"] and ans["position"] == pos, ans
        result.append(level(c, k, i, depth, pos, lens))
    return result


def desktop(gui, exe, home, work, proof, expected, revision, *, narrow=False):
    from client import Client
    work = work / ("narrow" if narrow else "wide")
    work.mkdir()
    steps = ["resize:840x600" if narrow else "resize:1320x830", f"id:resume/{ENV}"]
    names = ("leaf", "middle", "root")
    for index, name in enumerate(names):
        if index:
            steps.append("id:stage/syncBack" if narrow else "id:stage/back")
        steps += ["live:0.25", f"snap:{work}/{name}.png", f"targets:{work}/{name}.json", "live:1.5"]
    cmd = [gui, "--studio", "--silent", f"--nanoui-snapshot={work}/end.png",
           "--nanoui-script=" + ";".join(steps)]
    if narrow:
        cmd.append("--nanoui-dark")
    process = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                               env=dict(os.environ, CUTRANS_HOME=str(home)))

    def targets(name):
        path = work / (name + ".json")
        end = time.monotonic() + 20
        while time.monotonic() < end and process.poll() is None:
            if path.exists():
                try:
                    return {row["id"]: row for row in json.loads(path.read_bytes()) if row["available"]}
                except json.JSONDecodeError:
                    pass
            time.sleep(0.02)
        raise RuntimeError(f"桌面未到达 {name}")

    captures = []
    try:
        targets("leaf")
        with Client(exe, home=home, mode="attach") as peer:
            space, = peer.call("env.list")["spaces"]
            k = dict(space=space["space"], **IDENTITY)
            assert peer.call("view.attach", **k)["connections"] == 2
            for name, ref in zip(names, expected):
                rows = targets(name)
                assert rows["composition/" + str(ref["id"])]["selected"]
                assert rows["image/stage"]["label"] == EDITOR
                assert "transport/ruler" not in rows and "transport/play" not in rows
                assert ("stage/back" in rows) == bool(ref["depth"])
                if narrow:
                    assert "view/inspector/more" in rows
                else:
                    assert rows["view/field/grid"]["selected"] == ref["grid"]
                assert any(r["selected"] and r["label"] == ref["ink"] for r in rows.values())
                view = {key: ref[key] for key in ("lens", "ink", "grid")}
                actual = level(peer, k, ref["id"], ref["depth"], ref["position"], view)
                assert actual == ref, actual
                capture = dict(id=ref["id"], depth=ref["depth"], position=ref["position"],
                               zoom=ref["lens"]["zoom"])
                if not narrow or name == "middle":
                    image = proof / ("path-narrow.png" if narrow else "path-" + name + ".png")
                    image.write_bytes((work / (name + ".png")).read_bytes())
                    capture.update(file=image.name, sha256=digest(image))
                captures.append(capture)
        out, err = process.communicate(timeout=30)
        assert process.returncode == 0, err
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=10)
    summary = json.loads(out)
    assert summary["depth"] == 0 and summary["id"] == expected[-1]["id"]
    assert summary["revision"] == revision and not summary["layoutIssue"], summary
    assert all(summary[key] == value for key, value in IDENTITY.items())
    return dict(pid=process.pid, layers=captures, revision=summary["revision"])


def restore_doc(c, k, doc):
    c.call("view.update", **k, id=doc["target"])
    token = c.call("view.read", **k)["token"]
    reply = c.call("view.write", **k, document=doc, token=token)
    assert reply["document"] == doc
    c.call("view.flush")


def change(c, space, mid, patch):
    revision = c.call("read", space=space, id=mid)["revision"]
    answer = c.call("patch", space=space, id=mid, revision=revision, patches=[patch])
    assert c.call("env.flush", space=space)["savedRevision"] == answer["revision"]


def broken_link(session, path, ids, action):
    from client import ToolError
    root, mid, leaf, spare = ids
    original = digest(path)
    if action == "replace":
        patch = dict(op="replace", path=SHEET, value=spare)
        reason = "StaleReference"
    else:
        patch = dict(op="remove", path="/folds/@a")
        reason = "PathNotFound"
    with session() as c:
        space = c.call("open", environment=ENV)["space"]
        k = dict(space=space, **IDENTITY)
        # 使用脱离自动保存的独立副本，才能在原文件上验证下一次冷启动。
        active = c.call("view.open", **k, name=FILE)
        assert not active["warnings"] and active["id"] == leaf
        change(c, space, mid, patch)
        history = c.call("nav.state", **k)["history"]
        assert [h["linked"] for h in history] == [True, False]
        try:
            c.call("nav.back", **k, request=dict(sync=True))
        except ToolError as error:
            assert error.payload["err"] == "StaleReference", error
        else:
            raise AssertionError("断链后仍能同步返回")
        reply = c.call("nav.back", **k)
        assert reply["id"] == mid and not reply["linked"] and reply["position"] == MID_POS
    with session() as c:
        k, response = resume(c)
        assert any(w["code"] == reason and SHEET in w["subject"] and not w["preserved"]
                   for w in response["warnings"]), response
        assert not response["views"][0].get("name")
        parent = level(c, k, mid, 1, MID_POS, MID)
        assert c.call("read", space=k["space"], id=mid, path=OTHER)["value"] == leaf
        c.call("nav.back", **k)
        top = level(c, k, root, 0, ROOT_POS, ROOT)
        c.call("view.flush")
        if action == "replace":
            change(c, k["space"], mid, dict(op="replace", path=SHEET, value=leaf))
    assert digest(path) == original
    return dict(warnings=response["warnings"], liveSyncError="StaleReference", layers=[parent, top],
                protectedViewSha256=original)


def missing_packages(session, path, work, initial, doc):
    before = digest(path)
    with session() as c:
        for pkg in reversed(PACKAGES[1:]):
            c.call("uninstall", plugin=pkg)
    with session() as c:
        k, status = resume(c)
        warnings = status["warnings"]
        for pkg in PACKAGES[1:]:
            paths = {w["path"] for w in warnings if w["code"] == "MissingPackage"
                     and pkg in w["subject"] and w["preserved"]}
            assert len(paths) >= 3 and all(any(f"/trail/{i}/" in p for p in paths) for i in range(2)), status
        assert status["views"][0]["name"] == FILE and not c.call("view.attach", **k)["states"]
        assert c.call("view.read", **k)["document"] == doc
        assert c.call("observe", space=k["space"], id=initial["id"]) == initial
        c.call("view.flush")
    assert digest(path) == before
    with session() as c:
        for pkg in PACKAGES[1:]:
            c.call("install", path=str(work / (pkg + ".cti")))
        k, status = resume(c)
        assert not status["warnings"] and c.call("view.read", **k)["document"] == doc
        assert c.call("observe", space=k["space"], id=initial["id"]) == initial
    return dict(warnings=warnings, protectedViewSha256=before, restored=True,
                unchangedRevision=initial["revision"])


def verify(release, work, proof):
    sdk = release / "SDK"
    sys.path.insert(0, str(sdk))
    from client import Client, install_services
    gui = release / "Cutrans 0.46.app/Contents/MacOS/cutrans"
    exe = gui.with_name("cutrans-headless")
    home = work / "profile"
    path = home / "Views" / (FILE + ".view")
    build(sdk, work)
    services = install_services(exe, home, release / "Plugins", services=["mcp", "gui", "encode.png"])
    report = dict(sha256={str(p.relative_to(release)): digest(p) for p in (gui, exe, sdk / "client.py")},
                  cti={name: digest(work / (name + ".cti")) for name in PACKAGES}, services=services, mcp=[])

    @contextmanager
    def session():
        with Client(exe, home=home, mode="isolated") as c:
            proc = c.process
            yield c
        assert proc.returncode == 0
        report["mcp"].append(proc.pid)

    with session() as c:
        k, ids = setup(c, work)
        root, mid, leaf, _ = ids
        initial = c.call("observe", space=k["space"], id=root)
        assert initial["request"] == {} and initial["format"] == "paper.marks"
        assert ROOT_POS in initial["value"]["marks"] and len(initial["value"]["marks"]) == 11
        report["branches"] = alternatives(c, k, ids)
        report["before"] = enter(c, k, ids)
        doc = remember(c, k)
        assert [h["hit"]["branch"] for h in doc["trail"]] == ["bottom", "left"]
        report["history"] = c.call("nav.state", **k)["history"]
        assert initial == c.call("observe", space=k["space"], id=root)
    file = json.loads(path.read_bytes())
    assert file["kind"] == "view" and file["uid"]
    assert dict(file["entries"][file["active"]], environment=file["environment"]) == doc
    with session() as c:
        k, status = resume(c)
        assert not status["warnings"] and c.call("view.read", **k)["document"] == doc
        alt = dict(k, viewId="sync")
        c.call("view.open", **alt, name=FILE)
        report["sync"] = back(c, alt, ids, True)
        report["ordinary"] = back(c, k, ids, False)
        assert report["ordinary"] == report["before"]
        assert initial == c.call("observe", space=k["space"], id=root)
        restore_doc(c, k, doc)
    for key, route in (("desktop", "ordinary"), ("darkNarrow", "sync")):
        report[key] = desktop(gui, exe, home, work, proof, report[route], initial["revision"],
                              narrow=(route == "sync"))
        with session() as c:
            k, status = resume(c)
            assert not status["warnings"] and status["views"][0]["id"] == root
            assert status["views"][0]["position"] == report[route][-1]["position"]
            restore_doc(c, k, doc)
            assert initial == c.call("observe", space=k["space"], id=root)
    report["projection"] = initial
    report["missing"] = missing_packages(session, path, work, initial, doc)
    # 所有写入该文件的进程均已退出。在磁盘单改中间层取景，再核对上、下层。
    file = json.loads(path.read_bytes())
    file["entries"][file["active"]]["trail"][1]["states"]["paper"]["value"]["zoom"] = 1.25
    path.write_text(json.dumps(file, ensure_ascii=False, indent=2))
    edited = dict(file["entries"][file["active"]], environment=file["environment"])
    with session() as c:
        k, reply = resume(c)
        assert not reply["warnings"] and c.call("view.read", **k)["document"] == edited
        assert level(c, k, leaf, 2, MOVED, LEAF) == report["before"][0]
        c.call("nav.back", **k)
        report["diskEdit"] = level(c, k, mid, 1, MID_POS, settings(1.25, 0.5, 0.625, "朱印"))
        assert report["diskEdit"]["png"] != report["before"][1]["png"]
        c.call("nav.back", **k)
        assert level(c, k, root, 0, ROOT_POS, ROOT) == report["before"][2]
        assert c.call("observe", space=k["space"], id=root) == initial
        restore_doc(c, k, doc)
    report["redirect"] = broken_link(session, path, ids, "replace")
    report["delete"] = broken_link(session, path, ids, "remove")
    (proof / "path.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print("折纸印花通过", proof / "path.json")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("请给出包含 SDK、签名应用和 Plugins 的发行目录")
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as folder:
        os.environ["TMPDIR"] = folder
        verify(Path(sys.argv[1]).resolve(), Path(folder), Path(os.environ["CUTRANS_PROOF_DIR"]))
