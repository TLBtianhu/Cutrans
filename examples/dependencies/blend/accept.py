"""使用同一次发行的 SDK 与应用。只在独立的临时用户运行。"""
import base64
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import zlib

root = Path(sys.argv[1]).resolve()
sdk = root / "SDK"
programs = root / "Cutrans 0.49.app/Contents/MacOS"
source = Path(__file__).resolve().parent
proof = Path(os.environ["CUTRANS_PROOF_DIR"]).resolve()
sys.path.insert(0, str(sdk))
from client import install_services, Client, ToolError

FMT, APP = "blend.inks", "blend.ridges"
EAST, WEST = "blend.east", "blend.west"
E, W = EAST + "/ink", WEST + "/ink"
SCENE = "山色"
REQUEST = {"width": 480, "height": 270}
report = {"candidates": {}, "frames": {}, "desktop": {}, "rejections": []}


def tool(name, *args):
    cmd = [sys.executable, "-B", str(sdk / name), *args]
    return subprocess.check_output(cmd, text=True)


def build(work):
    paths = {}
    for name in (FMT, APP, EAST, WEST):
        files = source / name / "files"
        paths[name] = work / (name if files.exists() else name + ".cti")
        opts = ["--lib", source / FMT] if name != FMT else []
        if files.exists():
            opts += ["--files", files]
        tool("pack.py", source / name, paths[name], *opts)
    # 另打同包名、同资源键但附件不同的一版，专测按摘要重开。
    alternate = work / "another"
    (alternate / "sky").mkdir(parents=True)
    (alternate / "sky/ink.txt").write_text("#FFFFFF\n" * 5)
    tool("pack.py", source / WEST, work / "release2", "--lib", source / FMT,
         "--files", alternate, "--release", "2")
    return paths


def mock(ink, sun):
    args = [source / APP, "--lib", source / FMT,
            "--values", json.dumps({"ink": ink, "sun": sun}), "--request", json.dumps(REQUEST)]
    if ink:
        args += ["--lib", source / ink.split("/")[0]]
    result = json.loads(tool("mock.py", *args))["result"]
    assert result["bytes"] == REQUEST["width"] * REQUEST["height"] * 4
    return result["sha256"]


def rgba(png):
    # 构建 82 的 MCP 发回 RGBA8，每行采用 PNG 过滤器 0。按原始像素与 mock 对照。
    assert png[:8] == b"\x89PNG\r\n\x1a\n" and png[24:26] == b"\x08\x06"
    p, compressed = 8, bytearray()
    while p < len(png):
        n, kind = struct.unpack_from(">I4s", png, p)
        if kind == b"IDAT":
            compressed.extend(png[p + 8:p + 8 + n])
        p += 12 + n
    rows = zlib.decompress(compressed)
    stride = 1 + REQUEST["width"] * 4
    assert len(rows) == stride * REQUEST["height"] and set(rows[::stride]) == {0}
    return b"".join(rows[i + 1:i + stride] for i in range(0, len(rows), stride))


def refused(c, reason, operation, **args):
    try:
        c.call(operation, **args)
    except ToolError as e:
        assert e.payload["err"] == reason, e.payload
        report["rejections"].append(e.payload["message"])
        return e.payload["message"]
    raise AssertionError(f"{operation} 应报告 {reason}")


def labels(c, target, phase, *options):
    r = c.call("candidates", path="/ink", **target)
    assert r["kind"] == "resource"
    assert r["items"][0] == {"value": "", "label": "无"}
    result = {row["value"]: row["label"] for row in r["items"]}
    assert len(result) == len(r["items"]) and set(result) == {"", *options}
    for item in r["items"][1:]:
        assert item["format"] == "blend.five" and item["description"]
        assert item["label"].startswith("暮色")
        if len(options) > 1:
            assert item["value"] in item["label"]
    report["candidates"][phase] = {"revision": r["revision"], "labels": result}
    return result


def check(c, target, phase, ink, sun, revision):
    space = target["space"]
    state = c.call("read", **target)
    values = {"ink": ink, "sun": sun}
    assert state["value"] == values and state["revision"] == revision, state
    saved = c.call("env.flush", space=space)
    assert not saved["pending"] and not saved["error"]
    assert saved["revision"] == saved["savedRevision"] == revision
    observed = c.call("observe", request=REQUEST, revision=revision, **target)
    assert observed["revision"] == revision
    png = base64.b64decode(observed["image"])
    pixels = rgba(png)
    digest = hashlib.sha256(pixels).hexdigest()
    key = f"{ink or 'empty'}-{sun}"
    if key not in report["frames"]:
        report["frames"][key] = mock(ink, sun)
        (proof / (key.replace("/", "-") + ".png")).write_bytes(png)
    assert digest == report["frames"][key]
    assert pixels[:3].hex() == {"": "646e79", E: "386595", W: "452b68"}[ink]
    report[phase] = dict(revision=revision, values=values, sha256=digest)
    return digest


def menu(home, work, num, theme, name, expected, selected, actions):
    targets = work / f"{name}.json"
    script = ["resize:840x600", f"id:composition/{num}", "id:tab/inspector", "id:field/ink",
              f"targets:{targets}", f"snap:{proof}/{name}.png", *actions]
    cmd = [programs / "cutrans", "--studio", "--silent", "--environment", SCENE,
           *(["--nanoui-dark"] if theme == "dark" else []), f"--nanoui-script={';'.join(script)}",
           f"--nanoui-snapshot={proof}/{name}-end.png"]
    run = subprocess.run(cmd, env={**os.environ, "CUTRANS_HOME": str(home)},
                         capture_output=True, text=True, timeout=45)
    assert run.returncode == 0, (run.stdout, run.stderr)
    result = json.loads(run.stdout)
    assert result["id"] == num and not result["message"], result
    options = {o["id"]: o for o in json.loads(targets.read_text())
               if o["id"].startswith("option/ink/")}
    expected_ids = {"option/ink/" + k.replace("/", "%2F"): title for k, title in expected.items()}
    assert {k: v["label"] for k, v in options.items()} == expected_ids, options
    assert all(o["available"] for o in options.values())
    assert [k for k, o in options.items() if o["selected"]] == [
        "option/ink/" + selected.replace("/", "%2F")]
    report["desktop"][name] = dict(options=expected_ids, theme=theme, revision=result["revision"])
    return result["revision"]


def cut(ink, position):
    return ["key:escape", "id:tab/cut", "id:cut/text", "chord:cmd+a",
            "type:" + json.dumps({"ink": ink, "sun": position}), "id:cut/commit", "live:0.25"]


def run(work):
    home = work / "author"
    paths = build(work)

    install_services(programs / 'cutrans-headless', home, sdk.parent / "Plugins")
    def connect(user=home):
        return Client(programs / "cutrans-headless", home=user, mode="isolated")

    def opened(c):
        return {"space": c.call("open", environment=SCENE)["space"], "id": num}

    with connect() as c:
        for name in (FMT, APP):
            c.call("install", path=str(paths[name]))
        c.call("env.create", environment=SCENE)
        s = c.call("open", environment=SCENE)["space"]
        created = c.call("create", space=s, plugin=APP)
        num, rev = created["id"], created["revision"]
        t = dict(space=s, id=num)
        empty = labels(c, t, "empty")
        grey = check(c, t, "grey", "", 67, rev)
        c.call("close", space=s)
    assert menu(home, work, num, "dark", "empty", empty, "",
                ["key:escape", "id:tab/stage", "live:0.5"]) == rev

    with connect() as c:
        t = opened(c)
        s = t["space"]
        c.call("install", path=str(paths[EAST]))
        labels(c, t, "single", E)
        c.call("install", path=str(paths[WEST]))
        both = labels(c, t, "both", E, W)
        assert check(c, t, "installed", "", 67, rev) == grey
        result = c.call("env.export", space=s, includePackages=True, path=str(work / "neutral"))
        assert set(result["packages"]) == {FMT, APP}
        report["neutralPackages"] = result["packages"]
        c.call("uninstall", plugin=WEST)
        labels(c, t, "unselectedRemoved", E)
        c.call("install", path=str(paths[WEST]))
        refused(c, "MissingResource", "patch", **t, revision=rev, patches=[
            {"op": "replace", "path": "/ink", "value": EAST + "/missing"}])
        c.call("patch", **t, revision=rev, patches=[{"op": "replace", "path": "/ink", "value": E}])
        east = check(c, t, "patch", E, 67, rev + 1)
        assert east != grey
        c.call("undo", space=s, revision=rev + 1)
        assert check(c, t, "undo", "", 67, rev + 2) == grey
        c.call("redo", space=s, revision=rev + 2)
        assert check(c, t, "redo", E, 67, rev + 3) == east
        c.call("plugin.set", plugin=EAST, enabled=False)
        labels(c, t, "selectedDisabled", W)
        assert check(c, t, "selectedDisabled", E, 67, rev + 3) == east
        c.call("plugin.set", plugin=EAST, enabled=True)
        c.call("plugin.set", plugin=WEST, enabled=False)
        hidden = labels(c, t, "westDisabled", E)
        # 停用仅隐藏入口。用完整 ID 写确定值，分别验证 MCP 和桌面 CUT 的行为。
        c.call("patch", **t, revision=rev + 3, patches=[{"op": "replace", "path": "/ink", "value": W}])
        west = check(c, t, "patchHidden", W, 67, rev + 4)
        assert west != east
        c.call("undo", space=s, revision=rev + 4)
        check(c, t, "beforeCut", E, 67, rev + 5)
        c.call("close", space=s)

    r = menu(home, work, num, "light", "disabled", hidden, E, cut(W, 67))
    assert r == rev + 6
    with connect() as c:
        t = opened(c)
        assert check(c, t, "cutHidden", W, 67, r) == west
        c.call("plugin.set", plugin=WEST, enabled=True)
        assert labels(c, t, "enabled", E, W) == both
        c.call("close", space=t["space"])

    # 在同一个界面先按完整键改选，再到 CUT 核对值并看舞台画面。
    r2 = menu(home, work, num, "light", "menu", both, W, [
        "id:option/ink/blend.east%2Fink", "live:0.25", "id:tab/cut", f"snap:{proof}/cut.png",
        "id:tab/stage", "live:0.5", f"snap:{proof}/stage.png", "id:field/ink"])
    assert r2 == r + 1
    with connect() as c:
        t = opened(c)
        assert check(c, t, "gui", E, 67, r2) == east
        c.call("close", space=t["space"])
    r3 = menu(home, work, num, "dark", "cut-menu", both, E,
              cut(W, 40) + [f"snap:{proof}/cut-dark.png", "id:tab/stage", "live:0.5"])
    assert r3 == r2 + 1

    raw, delivery = work / "raw", work / "delivery"
    with connect() as c:
        t = opened(c)
        final = check(c, t, "cut", W, 40, r3)
        assert final != west
        c.call("env.export", space=t["space"], path=str(raw))
        receipt = c.call("env.export", space=t["space"], includePackages=True, path=str(delivery))
        pins = receipt["packages"]
        assert set(pins) == {FMT, APP, WEST}
        assert {d.name for d in (delivery / "Packages").iterdir()} == set(pins)
        attachment, = (delivery / "Packages").rglob("ink.txt")
        assert attachment.read_bytes() == (source / WEST / "files/sky/ink.txt").read_bytes()
        for folder in (raw, delivery / "Environments" / SCENE):
            assert json.loads((folder / "environment.json").read_text())["plugins"] == pins
            text = json.loads((folder / f"Compositions/{num}.cut").read_text())
            assert text["values"] == {"ink": W, "sun": 40}
        report["packages"] = pins
        report["exportedCut"] = text
        refused(c, "PackageInUse", "uninstall", plugin=WEST, force=True)
        c.call("close", space=t["space"])
        refused(c, "PackageInEnvironments", "uninstall", plugin=WEST)
        c.call("uninstall", plugin=WEST, force=True)
        message = refused(c, "MissingPackage", "open", environment=SCENE)
        assert WEST + "@" + pins[WEST][:8] in message
        c.call("install", path=str(work / "release2"))
        message = refused(c, "PackageDigestMismatch", "open", environment=SCENE)
        assert WEST + "@" + pins[WEST][:8] in message
        c.call("install", path=str(paths[WEST]))
        t = opened(c)
        assert check(c, t, "restored", W, 40, r3) == final
        c.call("close", space=t["space"])

    install_services(programs / 'cutrans-headless', work / "recipient", sdk.parent / "Plugins")
    with connect(work / "recipient") as c:
        services = {p["name"]: p["digest"] for p in c.call("library")["packages"]}
        assert services and not services.keys() & pins.keys()
        refused(c, "MissingPackage", "env.import", environment=SCENE, path=str(raw))
        c.call("env.import", environment=SCENE, path=str(delivery))
        assert {p["name"]: p["digest"] for p in c.call("library")["packages"]} == {**services, **pins}
        t = opened(c)
        labels(c, t, "recipient", W)
        assert check(c, t, "received", W, 40, r3) == final
        c.call("close", space=t["space"])


if __name__ == "__main__":
    cwd = Path.cwd()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        try:
            os.chdir(tmp)
            os.environ.update(HOME=tmp, TMPDIR=tmp)
            run(Path(tmp))
        finally:
            os.chdir(cwd)
    output = proof / "blend82.json"
    output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    print(f"远山验收通过，记录见 {output}")
