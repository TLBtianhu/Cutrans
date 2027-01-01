"""Exercise a single release's SDK, MCP and NanoUI in a disposable home."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

PLUGIN = "cove.sunset"
EDITOR = PLUGIN + "/sky"
TITLE = "暮湾"
ENV = "海岸"
SOURCE = Path(__file__).resolve().parent
ROOT = Path(sys.argv[1]).resolve()
SDK = ROOT / "SDK"
EXE = ROOT / "Cutrans 0.49.app" / "Contents" / "MacOS" / "cutrans"
OUT = Path(os.environ["CUTRANS_PROOF_DIR"])
DEFAULT = {"x": 0.64, "y": 0.42, "tone": "珊瑚"}
SIZE = {"width": 240, "height": 120}
sys.path.insert(0, str(SDK))
from client import install_services, Client


def stamp(home):
    """Compare file identity, modification time and contents after a flush."""
    result = {}
    root = home / "Environments" / ENV
    catalog = root / "environment.json"
    entries = json.loads(catalog.read_bytes())["compositions"]
    assert len(entries) == 2
    for path in (catalog, root / "next", *(root / "Compositions" / f"{key}.cut" for key in entries)):
        stat = path.stat()
        result[path.name] = (stat.st_ino, stat.st_mtime_ns, hashlib.sha256(path.read_bytes()).hexdigest())
    return result


def settled(c, space):
    saved = c.call("env.flush", space=space)
    assert not saved["pending"] and not saved["error"], saved
    assert saved["revision"] == saved["savedRevision"]
    return saved["revision"]


def mcp(c, space, a, b, home):
    left = dict(space=space, observer="alice", viewId="first")
    other = dict(space=space, observer="bob", viewId="first")
    right = dict(space=space, observer="alice", viewId="second")

    def frame(view, comp=b):
        return c.call("observe", **view, id=comp, editor=EDITOR, request=SIZE)

    def scene(view, preview=False):
        return c.call("observe", **view, id=b, request=SIZE, preview=preview)["image"]

    def point(token, phase, x, y):
        return c.call("pointer", **left, observation=token, phase=phase, x=x, y=y)

    start = settled(c, space)
    disk = stamp(home)
    for view in (other, right, left):
        assert not c.call("view", **view, id=b, editor=EDITOR)["settings"]["grid"]
    original = scene(other)
    first = frame(left)
    token = first["observation"]
    assert first["pointer"] and token > 0
    # Start on the grid icon, then cross into the image. The gesture keeps its target.
    point(token, "down", 15, 15)
    point(token, "drag", 130, 40)
    point(token, "up", 130, 40)
    assert c.call("state", **left)["view"]["settings"]["grid"]
    assert frame(left)["image"] != first["image"]
    for view in (right, other):
        assert not c.call("state", **view)["view"]["settings"]["grid"]
        assert frame(view)["image"] == first["image"]
    assert frame(left, a)["image"] == first["image"]
    assert scene(left) == original == scene(other)
    assert settled(c, space) == start and stamp(home) == disk

    token = frame(left)["observation"]
    point(token, "down", 80, 22)
    point(token, "drag", 150, 30)
    draft = scene(left, preview=True)
    assert draft != original and scene(left) == original == scene(other, preview=True)
    assert c.call("pointer", **left, observation=token, phase="cancel")["cancelled"]
    assert scene(left, preview=True) == original
    assert settled(c, space) == start and stamp(home) == disk

    token = frame(left)["observation"]
    point(token, "down", 80, 22)
    point(token, "drag", 150, 30)
    point(token, "drag", -1, 45)
    end = point(token, "up", 254, 60)
    assert end["revision"] == start + 1 and scene(other) == draft
    changed = c.call("read", space=space, id=b)["value"]
    assert changed == dict(DEFAULT, x=150/240, y=30/120), changed
    assert c.call("read", space=space, id=a)["value"] == DEFAULT
    c.call("undo", space=space)
    assert scene(other) == original and frame(left)["image"] != first["image"]
    assert settled(c, space) == start + 2
    return dict(start=start, gridOnlyUnwritten=True, cancelUnwritten=True,
                isolatedAcross=["observer", "viewId", "composition"],
                outsideRelease=changed, undo=start + 2)


def desktop(work, script, key=None, *, dark=False, ambiguous=False):
    path = OUT / (key + ".png") if key else work / "last.png"
    p = subprocess.run([EXE, "--studio", "--environment", ENV, "--silent",
                        "--nanoui-dark" if dark else "--nanoui-light",
                        "--nanoui-snapshot=" + str(path), "--nanoui-script=" + script],
                       capture_output=True, text=True, timeout=45)
    if ambiguous:
        assert p.returncode and "AmbiguousTarget" in p.stderr, p
        return p.stderr
    assert not p.returncode and path.is_file(), p
    return json.loads(p.stdout)


def gui(work, home, a, b, start):
    def readback(revision):
        with Client(EXE, mode="isolated") as c:
            s = c.call("open", environment=ENV)["space"]
            assert settled(c, s) == revision
            assert c.call("read", space=s, id=a)["value"] == DEFAULT
            assert not c.call("view", space=s, id=b, editor=EDITOR)["settings"]["grid"]
            return c.call("read", space=s, id=b)["value"]

    assert readback(start) == DEFAULT
    disk = stamp(home)
    targets = work / "targets.json"
    head = f"id:composition/{b};"
    msg = desktop(work, f"click:{TITLE};id:composition/new", ambiguous=True)
    selected = desktop(work, head + f"targets:{targets}", "light")
    assert selected["id"] == b and selected["revision"] == start
    all_rows = [r for r in json.loads(targets.read_text()) if r["label"] == TITLE]
    ids = [f"composition/{a}", f"composition/{b}"]
    assert {r["id"] for r in all_rows} == set(ids) and all(i in msg for i in ids)
    assert [r["id"] for r in all_rows if r["selected"]] == [ids[1]]
    canvas, = [r for r in json.loads(targets.read_text()) if r["id"] == f"surface/{b}/{b}/{EDITOR}/root.0"]
    pixels, scale = canvas["pixels"], canvas["deviceScale"]
    def point(x, y):
        px = pixels["x"] + x * pixels["w"]
        py = pixels["y"] + y * pixels["h"]
        def covers(r):
            return r["x"] <= px < r["x"] + r["w"] and r["y"] <= py < r["y"] + r["h"]
        assert covers(canvas["visiblePixels"]) and not any(map(covers, canvas["occludedPixels"]))
        return f"{px/scale},{py/scale}"
    side = min(pixels["w"], pixels["h"]) * 0.15
    button = point(0.82 * side / pixels["w"], 0.82 * side / pixels["h"])
    begin = point(0.6, 0.4)
    end = point(0.375, 0.25)
    outside = f"{pixels['x']/scale - 10},{(pixels['y'] + 0.5*pixels['h'])/scale}"
    grid = desktop(work, head + f"at:{button}", "dark", dark=True)
    assert grid["id"] == b and grid["revision"] == start
    assert readback(start) == DEFAULT and stamp(home) == disk
    cancel = desktop(work, head + f"down:{begin};move:{end};key:escape;up")
    assert cancel["revision"] == start and readback(start) == DEFAULT and stamp(home) == disk
    drag = f"down:{begin};move:{end};move:{outside};up"
    undo = desktop(work, head + drag + ";id:studio/undo")
    assert undo["revision"] == start + 2 and readback(start + 2) == DEFAULT
    moved = desktop(work, head + drag, "released")
    assert moved["revision"] == start + 3
    position = readback(start + 3)
    assert position == dict(DEFAULT, x=0.375, y=0.25), position
    color = desktop(work, head + "click:暮紫", "tone", dark=True)
    assert color["revision"] == start + 4
    assert readback(start + 4) == dict(position, tone="暮紫")
    small = desktop(work, "resize:940x680;" + head + "click:珊瑚", "narrow")
    assert small["revision"] == start + 5 and readback(start + 5) == position
    compact = desktop(work, "resize:840x800;" + head + "click:暮紫", "compact", dark=True)
    assert compact["revision"] == start + 6
    assert readback(start + 6) == dict(position, tone="暮紫")
    return dict(start=start, ambiguous=ids, selected=b, gridOnlyUnwritten=True,
                undo=start + 2, outsideRelease=position, tone="暮紫",
                narrowTone="珊瑚", compactTone="暮紫", escapeUnwritten=True, saved=start + 6)


def verify(work):
    home = work / "home"
    os.environ.update(TMPDIR=str(work), CUTRANS_HOME=str(home))
    # Use the desktop's bundled Runtime.
    os.environ.pop("CUTRANS_RUNTIME", None)
    package = work / (PLUGIN + ".cti")
    subprocess.run([sys.executable, "-B", SDK / "pack.py", SOURCE, package], check=True)
    install_services(EXE, os.environ['CUTRANS_HOME'], SDK.parent / "Plugins")
    with Client(EXE, mode="isolated") as c:
        c.call("install", path=str(package))
        c.call("env.create", environment=ENV)
        s = c.call("open", environment=ENV)["space"]
        a, b = [c.call("create", space=s, plugin=PLUGIN, title=TITLE)["id"] for _ in range(2)]
        result = mcp(c, s, a, b, home)
    report = {"release": ROOT.name, "plugin": PLUGIN, "mcp": result,
              "gui": gui(work, home, a, b, result["undo"])}
    text = json.dumps(report, ensure_ascii=False, indent=2)
    (OUT / "checks.json").write_text(text + "\n")
    print(text)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as folder:
        verify(Path(folder))
