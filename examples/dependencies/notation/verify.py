"""Build from the public SDK, then test the signed app in blank profiles."""
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib

SRC = Path(__file__).resolve().parent
SDK = Path(sys.argv[1]).resolve()
APP = SDK.parent / "Cutrans 0.46.app/Contents/MacOS/cutrans"
sys.path.insert(0, str(SDK))
from client import install_services, Client, ToolError

BASE = {"loom.notation", "loom.sample"}
EAST, WEST = "loom.east/twill", "loom.west/twill"
DIAMOND, BASKET = "loom.east/diamond", "loom.west/basket"
ENV = "织物打样"
LOG = {}


def pack(name, output, files=None):
    args = [sys.executable, "-B", SDK / "pack.py", SRC / name, output]
    if name != "loom.notation":
        args += ["--lib", SRC / "loom.notation"]
    if files:
        args += ["--files", files]
    subprocess.run(args, check=True)
    return str(output)


def build(work):
    packages = {}
    for name in ["loom.notation", "loom.sample", "loom.east", "loom.west"]:
        files = SRC / name / "files"
        if files.exists():
            packages[name] = pack(name, work / name, files)
        else:
            packages[name] = pack(name, work / (name + ".cti"))
    return packages


def expect_error(key, code, call, **args):
    try:
        call(**args)
    except ToolError as e:
        assert e.payload["err"] == code, e.payload
        LOG[key] = e.payload
        return
    raise AssertionError(key)


def change(c, target, revision, card):
    return c.call("patch", **target, revision=revision,
                  patches=[dict(op="replace", path="/card", value=card)])["revision"]


def check_image(c, target, card, *, reverse=False):
    # Odd pitch 9 gives exact center pixels. Build 81 emits unfiltered RGBA8.
    result = c.call("observe", **target, request={"width": 288, "height": 162})
    png = base64.b64decode(result["image"])
    assert struct.unpack(">IIBBBBB", png[16:29]) == (288, 162, 8, 6, 0, 0, 0)
    p, compressed = 8, bytearray()
    while p < len(png):
        size = int.from_bytes(png[p:p + 4], "big")
        if png[p + 4:p + 8] == b"IDAT":
            compressed.extend(png[p + 8:p + 8 + size])
        p += size + 12
    data = zlib.decompress(compressed)
    stride = 1 + 288 * 4
    assert len(data) == 162 * stride and not any(data[::stride])
    if card:
        package, key = card.split("/")
        grid = (SRC / package / "files" / (key + ".card")).read_text().splitlines()
    for j in range(18):
        for i in range(32):
            warp = grid[j % 8][i % 8] == "#" if card else (i + j) % 2 == 0
            rgba = "ffc983ff" if warp != reverse else "216775ff"
            pos = (j * 9 + 4) * stride + 1 + (i * 9 + 4) * 4
            assert data[pos:pos + 4].hex() == rgba, (card, i, j)
    digest = hashlib.sha256(data).hexdigest()
    key = (card or "平纹") + ("反面" if reverse else "")
    hashes = LOG.setdefault("各图解压后摘要", {})
    assert hashes.setdefault(key, digest) == digest
    return result["revision"]


def desk(name, script, theme, revision):
    result = subprocess.run([
        APP, "--studio", "--silent", "--environment", ENV, "--nanoui-" + theme,
        "--nanoui-snapshot=" + str(Path.cwd() / (name + ".png")),
        "--nanoui-script=resize:840x600;id:composition/1;" + script
    ], check=True, text=True, stdout=subprocess.PIPE, timeout=30)
    status = json.loads(result.stdout)
    assert status["revision"] == revision and not status["message"], status
    LOG.setdefault("桌面修订", {})[name] = status["revision"]


def targets(name):
    return {r["id"]: r for r in json.loads(Path(name).read_text())}


def check_disk(home, revision, card):
    folder = home / "Environments" / ENV
    meta = json.loads((folder / "environment.json").read_text())
    cut = json.loads((folder / "Compositions/1.cut").read_text())
    assert cut["values"]["card"] == card and meta["revision"] == revision
    assert set(meta["plugins"]) == BASE | ({card.split("/")[0]} if card else set())
    LOG.setdefault("落盘纹板与依赖", {})[revision] = [card, sorted(meta["plugins"])]


def verify(work, proof):
    home = work / "author"
    os.environ.update(HOME=str(work), TMPDIR=str(work), CUTRANS_HOME=str(home))
    os.environ.pop("CUTRANS_RUNTIME", None)
    os.chdir(work)
    packages = build(work)
    install_services(APP, os.environ['CUTRANS_HOME'], SDK.parent / "Plugins")
    with Client(APP, mode="isolated") as c:
        for name in ("loom.notation", "loom.sample"):
            c.call("install", path=packages[name])
        c.call("env.create", environment=ENV)
        s = c.call("open", environment=ENV)["space"]
        item = c.call("create", space=s, plugin="loom.sample")
        assert item["id"] == 1
        target = dict(space=s, id=1)
        empty = c.call("candidates", **target, path="/card")
        assert empty["items"] == [{"value": "", "label": "无"}]
        expect_error("未安装时选择", "MissingPackage", change,
                     c=c, target=target, revision=1, card=EAST)
        assert check_image(c, target, "") == 1
        c.call("env.flush", space=s)
    check_disk(home, 1, "")
    desk("empty", f"id:tab/inspector;id:field/card;targets:{work}/empty.json", "light", 1)
    options = [k for k in targets("empty.json") if k.startswith("option/card/")]
    assert options == ["option/card/"], options

    with Client(APP, mode="isolated") as c:
        s = c.call("open", environment=ENV)["space"]
        target = dict(space=s, id=1)
        for name, expected in [("loom.east", {"", EAST, DIAMOND}),
                               ("loom.west", {"", EAST, WEST, DIAMOND, BASKET})]:
            c.call("install", path=packages[name])
            row = c.call("candidates", **target, path="/card")
            assert row["revision"] == 1 and row["kind"] == "resource"
            assert {r["value"] for r in row["items"]} == expected
        labels = {r["value"]: r["label"] for r in row["items"]}
        assert EAST in labels[EAST] and WEST in labels[WEST]
        LOG["候选"] = labels
        rev = change(c, target, 1, BASKET)
        assert check_image(c, target, BASKET) == rev
        rev = change(c, target, rev, EAST)
        assert check_image(c, target, EAST) == rev
        rev = c.call("undo", space=s, revision=rev)["revision"]
        assert check_image(c, target, BASKET) == rev
        rev = c.call("redo", space=s, revision=rev)["revision"]
        assert check_image(c, target, EAST) == rev
        saved = c.call("env.flush", space=s)
        assert saved["savedRevision"] == rev and not saved["pending"]
    check_disk(home, rev, EAST)
    desk("west", f"id:tab/inspector;id:field/card;targets:{work}/open.json;"
         f"snap:{work}/menu.png;id:option/card/loom.west%2Ftwill;"
         f"targets:{work}/closed.json;snap:{work}/selected.png;id:tab/cut;"
         f"targets:{work}/cut.json;id:tab/stage;live:0.35", "dark", rev + 1)
    menu = targets("open.json")
    for value, label in labels.items():
        row = menu["option/card/" + value.replace("/", "%2F")]
        assert row["available"] and row["label"] == label and row["selected"] == (value == EAST)
    LOG["菜单收起后"] = targets("closed.json")["field/card"]["value"]
    text = targets("cut.json")["cut/text"]["value"]
    assert json.loads(text)["card"] == WEST
    rev += 1
    check_disk(home, rev, WEST)
    with Client(APP, mode="isolated") as c:
        target = dict(space=c.call("open", environment=ENV)["space"], id=1)
        assert check_image(c, target, WEST) == rev

    # The CUT caret starts at the beginning. Find the exact old value in the
    # widget text instead of assuming an indentation or a field order.
    assert text.count(WEST) == 1
    edit = "key:right;" * text.index(WEST) + "key:delete;" * len(WEST)
    desk("diamond", f"id:tab/cut;id:cut/text;{edit}type:{DIAMOND};id:cut/commit;"
         f"snap:{work}/cut.png;id:tab/stage;live:0.35", "light", rev + 1)
    rev += 1
    check_disk(home, rev, DIAMOND)

    bundle = work / "bundle"
    with Client(APP, mode="isolated") as c:
        s = c.call("open", environment=ENV)["space"]
        target = dict(space=s, id=1)
        assert check_image(c, target, DIAMOND) == rev
        assert c.call("read", **target)["value"]["card"] == DIAMOND
        export = c.call("env.export", space=s, path=str(bundle), includePackages=True)
        assert set(export["packages"]) == BASE | {"loom.east"}
        LOG["交接包"] = export["packages"]
        expect_error("打开时卸载", "PackageInUse", c.call, op="uninstall", plugin="loom.east")
        c.call("close", space=s)
        expect_error("关闭后卸载", "PackageInEnvironments", c.call,
                     op="uninstall", plugin="loom.east")
        c.call("uninstall", plugin="loom.east", force=True)
        expect_error("移除后重开", "MissingPackage", c.call, op="open", environment=ENV)
        # Repack the same keys with valid but differing contents in this temp directory.
        alternate = work / "alternate"
        shutil.copytree(SRC / "loom.east/files", alternate)
        shutil.copyfile(alternate / "twill.card", alternate / "diamond.card")
        c.call("install", path=pack("loom.east", work / "new", alternate))
        expect_error("只有同名异版", "PackageDigestMismatch", c.call, op="open", environment=ENV)
        c.call("install", path=packages["loom.east"])
        target = dict(space=c.call("open", environment=ENV)["space"], id=1)
        assert check_image(c, target, DIAMOND) == rev

    services = install_services(APP, work / 'recipient', SDK.parent / "Plugins")
    with Client(APP, home=work / "recipient", mode="isolated") as c:
        assert {p["name"] for p in c.call("library")["packages"]} == set(services)
        c.call("env.import", environment="收到", path=str(bundle))
        target = dict(space=c.call("open", environment="收到")["space"], id=1)
        assert check_image(c, target, DIAMOND) == rev
        row = c.call("candidates", **target, path="/card")
        assert {r["value"] for r in row["items"]} == {"", EAST, DIAMOND}
        rev = change(c, target, rev, EAST)
        assert check_image(c, target, EAST) == rev
        rev = c.call("patch", **target, revision=rev,
                     patches=[dict(op="replace", path="/reverse", value=True)])["revision"]
        assert check_image(c, target, EAST, reverse=True) == rev

    # A package's attachment hash says nothing about its weaving notation.
    # Keep this intentionally malformed edition out of the two working profiles.
    (alternate / "diamond.card").write_text("BAD-DATA\n")
    invalid = pack("loom.east", work / "invalid", alternate)
    install_services(APP, work / 'malformed', SDK.parent / "Plugins")
    with Client(APP, home=work / "malformed", mode="isolated") as c:
        for path in (packages["loom.notation"], packages["loom.sample"], invalid):
            c.call("install", path=path)
        s = c.call("blank")["space"]
        created = c.call("create", space=s, plugin="loom.sample")
        target = dict(space=s, id=created["id"])
        rev = change(c, target, created["revision"], DIAMOND)
        expect_error("附件不符合纹板格式", "PluginFailed", c.call, op="observe", **target)
        assert DIAMOND in LOG["附件不符合纹板格式"]["message"]
        assert c.call("read", **target)["value"]["card"] == DIAMOND
        rev = change(c, target, rev, "")
        assert check_image(c, target, "") == rev
    assert len(set(LOG["各图解压后摘要"].values())) == 6
    proof.mkdir(exist_ok=True, parents=True)
    for shot in work.glob("*.png"):
        shutil.copyfile(shot, proof / shot.name)
    (proof / "result.json").write_text(json.dumps(LOG, ensure_ascii=False, indent=2) + "\n")
    print("通过", proof)


if __name__ == "__main__":
    previous = Path.cwd()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as root:
        try:
            verify(Path(root), Path(os.environ["CUTRANS_PROOF_DIR"]))
        finally:
            os.chdir(previous)
