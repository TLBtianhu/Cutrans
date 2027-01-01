"""Run with python3 -B verify.py <distribution> inside a managed test task."""
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
DIST = Path(sys.argv[1]).resolve()
SDK = DIST / "SDK"
BIN = DIST / "Cutrans 0.46.app/Contents/MacOS"
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])
PLUGIN = "independent.restock"
PROJECT = "补货备忘"
STOCK = "/depots/@west/items/@m/stock"
sys.path.insert(0, str(SDK))
from client import install_services, Client, ToolError


def client():
    return Client(BIN / "cutrans-headless", mode="isolated", home=tmp / "home")


def patch(c, item, revision, *edits):
    changes = [dict(op="replace", path=k, value=v) for k, v in edits]
    return c.call("patch", **item, revision=revision, patches=changes)["revision"]


def quantity(c, item):
    return c.call("observe", **item)["value"]["quantity"]


def check_mcp(c, item, original):
    read = lambda **args: c.call("read", **item, **args)
    options = lambda field: c.call("candidates", **item, path="/" + field)["items"]
    depots = options("depot")
    assert [o["value"] for o in depots] == ["", "east", "west"]
    rev = patch(c, item, read()["revision"], ("/depot", "east"))
    skus = options("sku")
    assert [o["value"] for o in skus] == ["", "s", "m"]
    rev = patch(c, item, rev, ("/sku", "m"))
    assert quantity(c, item) == 30
    try:
        patch(c, item, rev, ("/depot", "west"))
    except ToolError as exc:
        assert exc.payload["err"] == "RebindRequired" and "/sku" in exc.payload["message"]
    else:
        raise AssertionError("Missing guard against rebinding the same SKU key")
    assert read()["revision"] == rev
    rev = patch(c, item, rev, ("/depot", "west"), ("/sku", "m"))
    assert options("sku") == skus and quantity(c, item) == 10
    old = read(path="/depots/1/items/1/stock")
    assert old["stablePath"] == STOCK and old["value"] == 40
    reordered = read()["value"]
    reordered["depots"].reverse()
    reordered["depots"][0]["items"].reverse()
    patch(c, item, rev, ("/depots", reordered["depots"]))
    assert options("sku") == [skus[0], skus[2], skus[1]]
    assert options("depot") == [depots[0], depots[2], depots[1]]
    patch(c, item, old["revision"], (old["path"], 31))
    edited = copy.deepcopy(reordered)
    edited["depots"][0]["items"][0]["stock"] = 31
    assert read()["value"] == edited and quantity(c, item) == 19
    c.call("undo", space=item["space"])
    assert read()["value"] == reordered and quantity(c, item) == 10
    for _ in range(4):
        c.call("undo", space=item["space"])
    assert read()["value"] == original
    return edited, {"depot": depots, "sku": skus, "stablePath": STOCK,
                    "rebind": "RebindRequired /sku", "quantities": [30, 10, 19, 10]}


def gui(steps, theme="light", ambiguous=()):
    image = tmp / (theme + ".png")
    result = subprocess.run([
        BIN / "cutrans", "--studio", "--environment", PROJECT, "--silent",
        "--nanoui-" + theme, "--nanoui-snapshot=" + str(image),
        "--nanoui-script=" + ";".join(steps)
    ], text=True, capture_output=True, timeout=40)
    if ambiguous:
        assert result.returncode and "AmbiguousTarget" in result.stderr, result.stderr
        assert all("id:" + key + " " in result.stderr for key in ambiguous), result.stderr
        return
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def targets(name):
    return f"targets:{tmp}/{name}.json"


def tree(name):
    rows = json.loads((tmp / (name + ".json")).read_text())
    return {r["id"]: r for r in rows}


def check_gui(ids, mcp):
    first, second = (f"composition/{i}" for i in ids)
    open_second = "id:" + second
    gui(["click:补货单"], ambiguous=(first, second))
    gui([open_second, "id:row/depots/@west", "click:信封"],
        ambiguous=("row/depots/@west/items/@s", "row/depots/@west/items/@m"))
    result = gui(["resize:840x600", open_second, "id:tab/inspector",
                  "id:field/depot", targets("depots"), "id:option/depot/east",
                  "id:field/sku", "id:option/sku:/depots/@east/items/m",
                  "id:field/depot", "id:option/depot/west", targets("cleared"),
                  "id:field/sku", targets("skus"), f"snap:{tmp}/menu.png",
                  "id:option/sku:/depots/@west/items/m", "click:本次补货",
                  "id:row/depots/@west", "id:list/up/depots",
                  "id:row/depots/@west/items/@m", "id:list/up/depots/@west/items",
                  targets("moved"), "id:field" + STOCK, "type:31", "key:enter",
                  targets("edited"), "id:studio/undo", targets("undo"),
                  "id:studio/redo", targets("redo"), "wait:0.25"], theme="dark")
    assert result["id"] == ids[1] and not result["message"], result
    assert tree("cleared")["field/sku"]["value"] == "无"
    for stage, key, prefix in [("depots", "depot", "option/depot/"),
                               ("skus", "sku", "option/sku:/depots/@west/items/")]:
        actual = {k: v["label"] for k, v in tree(stage).items() if k.startswith("option/")}
        assert actual == {prefix + o["value"]: o["label"] for o in mcp[key]}, actual
    moved = tree("moved")
    for prefix, left, right in [("row/depots/@", "west", "east"),
                                ("row/depots/@west/items/@", "m", "s")]:
        top, bottom = moved[prefix + left], moved[prefix + right]
        assert top["selected"] and not bottom["selected"]
        assert top["rect"]["y"] < bottom["rect"]["y"]
    stocks = [tree(t)["field" + STOCK]["value"] for t in ("moved", "edited", "undo", "redo")]
    assert stocks == ["40 件", "31 件", "40 件", "31 件"]
    light = gui([open_second, "id:row/depots/@west", "id:row/depots/@west/items/@m",
                 targets("light"), "wait:0.25"])
    assert light["revision"] == result["revision"] and light["id"] == ids[1]
    assert tree("light")["field" + STOCK]["value"] == "31 件"
    return {"ambiguous": ["补货单", "信封"], "id": ids[1], "revision": result["revision"],
            "stock": stocks, "clearedOnSwitch": True, "matchesMcp": True,
            "parentMoveEnabledWithChildSelected": moved["list/up/depots"]["available"]}


def verify():
    package = tmp / (PLUGIN + ".cti")
    pack = [sys.executable, "-B", SDK / "pack.py", ROOT]
    subprocess.run(pack + ["--check"], check=True)
    subprocess.run(pack + [package], check=True)
    with client() as c:
        c.call("install", path=str(package))
        c.call("env.create", environment=PROJECT)
        s = c.call("open", environment=PROJECT)["space"]
        ids = [c.call("create", space=s, plugin=PLUGIN)["id"] for _ in range(2)]
        original = c.call("read", space=s, id=ids[0])["value"]
        edited, mcp = check_mcp(c, dict(space=s, id=ids[1]), original)
        saved = c.call("env.flush", space=s)
        assert saved["savedRevision"] == saved["revision"]
    result = check_gui(ids, mcp)
    with client() as c:
        s = c.call("open", environment=PROJECT)["space"]
        assert c.call("read", space=s, id=ids[0])["value"] == original
        assert c.call("read", space=s, id=ids[1])["value"] == edited
        assert quantity(c, dict(space=s, id=ids[1])) == 19
        assert c.call("env.status", space=s)["savedRevision"] == result["revision"]
    for name in ("dark.png", "light.png", "menu.png"):
        (PROOF / name).write_bytes((tmp / name).read_bytes())
    report = {"status": "passed", "distribution": DIST.name, "plugin": PLUGIN,
              "mcp": mcp, "gui": result, "otherUnchanged": True, "reopenedQuantity": 19}
    (PROOF / "result.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as folder:
        tmp = Path(folder).resolve()
        os.environ.update(TMPDIR=folder, CUTRANS_HOME=str(tmp / "home"))
        os.environ.pop("CUTRANS_RUNTIME", None)
        install_services(BIN / 'cutrans-headless', tmp / 'home', SDK.parent / "Plugins")
        verify()
