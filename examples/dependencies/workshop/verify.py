"""Exercise the frozen SDK and released app with a disposable Cutrans home."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
DIST = Path(sys.argv[1]).resolve()
SDK = DIST / "SDK"
APP = DIST / "Cutrans 0.49.app" / "Contents/MacOS/cutrans"
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])
ENV = "社区工坊"
TICKETS, STEPS = "vistas.tickets/desk", "vistas.steps/desk"
sys.path.insert(0, str(SDK))
from client import install_services, Client, ToolError

REPORT = {"release": DIST.name, "gui": {}, "checks": {}, "surfaces": {}}
DARK = dict(theme="dark", size="840x600")


def pack(root):
    packages = []
    for name in ("day", "weekend", "tickets", "steps"):
        dest = root / (name + ".cti")
        args = [sys.executable, "-B", SDK / "pack.py", HERE / name, dest]
        if name != "day":
            args.extend(["--lib", HERE / "day"])
        subprocess.run(args, check=True)
        packages.append(dest)
    return packages


def open_env(c):
    return c.call("open", environment=ENV)["space"]


def setup(c, packages):
    for package in packages:
        c.call("install", path=str(package))
    c.call("env.create", environment=ENV)
    s = open_env(c)
    day, backup = [c.call("create", space=s, plugin="vistas.day", title="木工课", values=v)["id"]
                   for v in [{"am": 6, "pm": 3}, {"am": 4, "pm": 2}]]
    plan = c.call("create", space=s, plugin="vistas.weekend", title="周末排班",
                  values=dict(sat=day, sun=day))["id"]
    assert (day, backup, plan) == (1, 2, 3)
    return s


def studio(root, name, script="", theme="light", size="1000x700", attach=None):
    targets = root / (name + ".json")
    prefix = ["resize:" + size, "id:composition/3", "id:tab/inspector", "live:0.20"]
    cmd = [APP, "--studio", "--silent", "--environment", ENV,
           *(["--nanoui-dark"] if theme == "dark" else []),
           "--nanoui-snapshot=" + str(PROOF / (name + ".png")),
           "--nanoui-script=" + ";".join(prefix + ([script] if script else []) + ["targets:" + str(targets)])]
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as app:
        try:
            if attach:
                timeout = time.monotonic() + 15
                while not (root / "moving.json").exists():
                    if time.monotonic() > timeout or app.poll() is not None:
                        raise RuntimeError("GUI did not begin gesture")
                    time.sleep(.02)
                with Client(APP, mode="attach") as c:
                    attach(c)
            stdout, stderr = app.communicate(timeout=40)
        finally:
            if app.poll() is None:
                app.terminate()
                app.wait(timeout=5)
    p = subprocess.CompletedProcess(cmd, app.returncode, stdout, stderr)
    if p.returncode:
        print(p.stdout, p.stderr)
    p.check_returncode()
    state = json.loads(p.stdout.splitlines()[-1])
    data = json.loads(targets.read_text())
    REPORT["gui"][name] = {field: state[field] for field in ("id", "revision", "message")}
    REPORT["surfaces"][name] = [t["id"] for t in data if t["action"] == "editSurface"]
    print(name, state["id"], state["revision"], state["message"])
    return data, state["revision"]


def surfaces(targets, provider=TICKETS, sun=1):
    found = {a["id"]: a["rect"] for a in targets if a["action"] == "editSurface" and a["available"]}
    keys = [f"surface/3/1/{provider}/root.1/sat", f"surface/3/{sun}/{provider}/root.3/sun"]
    assert found.keys() == set(keys), found
    return [found[k] for k in keys]


def point(rect, x, y, action="at"):
    return f'{action}:{round(rect["x"] + rect["w"] * x)},{round(rect["y"] + rect["h"] * y)}'


def snap(name):
    return "live:0.15;snap:" + str(PROOF / (name + ".png"))


def editors(c, s, expected):
    assert c.call("editors", space=s, id=1, slot="capacity")["editors"] == expected


def check(c, s, stage, rev, am, pm, sun=1):
    daily = dict(am=am, pm=pm)
    days = dict(sat=1, sun=sun)
    for i, vals in enumerate([daily, dict(am=4, pm=2), days], start=1):
        result = c.call("read", space=s, id=i)
        assert result["revision"] == rev and result["value"] == vals, result
    assert c.call("observe", space=s, id=1)["value"] == dict(**daily, seats=am+pm)
    projection = c.call("observe", space=s, id=3)["value"]
    sunday = am + pm if sun == 1 else 6
    assert projection == dict(sat=am+pm, sun=sunday, seats=am+pm+sunday), projection
    saved = c.call("env.flush", space=s)
    assert saved["savedRevision"] == saved["revision"] == rev and not saved["pending"] and not saved["error"]
    REPORT["checks"][stage] = dict(revision=rev, source=daily, references=days, result=projection)


def press(c, context, n, editor=TICKETS):
    frame = c.call("observe", **context, id=1, editor=editor, request=dict(width=520, height=100))
    assert frame["pointer"] and frame["image"] and not frame["preview"]
    stroke = dict(**context, observation=frame["observation"])
    assert c.call("pointer", **stroke, phase="down", x=40*n+20, y=70)["preview"]
    return stroke


def dual(c, s):
    editors(c, s, [TICKETS, STEPS])
    items = c.call("candidates", space=s, id=3, path="/sun")["items"]
    assert [x["value"] for x in items] == [1, 2]
    REPORT["candidates"] = items
    a, b = [dict(space=s, observer="owner", viewId=key) for key in ("sat", "sun")]
    for ctx, selected in ((a, True), (b, False)):
        r = c.call("view", **ctx, id=1, editor=TICKETS, settings=dict(afternoon=selected))
        assert r["settings"] == dict(afternoon=selected)
        assert r["editor"] == TICKETS and r["editors"] == []  # embeddedOnly
    check(c, s, "views", 3, 6, 3)
    first, second = press(c, a, 3), press(c, b, 6)
    c.call("pointer", **first, phase="drag", x=300, y=70)
    c.call("pointer", **second, phase="drag", x=420, y=70)
    drafts = [c.call("observe", **ctx, id=1, preview=True)["value"] for ctx in (a, b)]
    assert drafts == [dict(am=6, pm=7, seats=13), dict(am=10, pm=3, seats=13)]
    REPORT["drafts"] = drafts
    check(c, s, "overlap", 3, 6, 3)
    c.call("pointer", **first, phase="up", x=300, y=70)
    c.call("pointer", **second, phase="up", x=420, y=70)
    check(c, s, "merged", 5, 10, 7)
    cancelled = press(c, a, 0)
    assert c.call("pointer", **cancelled, phase="cancel")["cancelled"]
    check(c, s, "cancel", 5, 10, 7)
    c.call("undo", space=s)
    c.call("undo", space=s)
    check(c, s, "undo", 7, 6, 3)


def desktop(root):
    targets, rev = studio(root, "start")
    assert rev == 7
    a, b = surfaces(targets)
    script = ";".join([
        point(a, .45, .24), snap("tabs"),
        point(a, 3.5/13, .70, "down"), point(a, 9.5/13, .70, "move"), snap("preview"),
        "key:escape", "up", snap("cancel"),
        point(a, 3.5/13, .70, "down"), point(a, 8.5/13, .70, "move"), "up", snap("commit"),
        point(b, 5.5/13, .70), snap("second"),
        "id:studio/undo", snap("undo"), "id:studio/redo", "live:0.1"])
    targets, rev = studio(root, "redo", script)
    assert rev == 11
    _, b = surfaces(targets)

    def rewire(c):
        s = open_env(c)
        check(c, s, "beforeSwitch", 11, 5, 8)
        edit = c.call("patch", space=s, id=3, revision=rev, patches=[
            dict(op="replace", path="/sun", value=2)])
        assert edit["revision"] == 12
        check(c, s, "duringSwitch", 12, 5, 8, sun=2)

    script = ";".join([
        point(b, 5.5/13, .70, "down"), point(b, 11.5/13, .70, "move"), snap("moving"),
        "targets:" + str(root / "moving.json"), "live:2", "up", "live:0.2"])
    targets, rev = studio(root, "rewired", script, attach=rewire)
    assert rev == 12
    surfaces(targets, sun=2)
    with Client(APP, mode="isolated") as c:
        check(c, open_env(c), "afterSwitch", 12, 5, 8, sun=2)

    menu, rev = studio(root, "sources", "id:field/sun", **DARK)
    assert rev == 12
    assert {t["id"] for t in menu if t["id"].startswith("option/sun/")} == {"option/sun/1", "option/sun/2"}
    script = ";".join([
        "id:field/sun", "id:option/sun/1", snap("linked"),
        "id:composition/1", "id:tab/cut", "id:cut/text",
        "chord:cmd+a", 'type:{"am":7,"pm":4}', "id:cut/commit", "live:0.15"])
    _, rev = studio(root, "cut", script, **DARK)
    assert rev == 14


def invalidate(c, s, op):
    stroke = press(c, dict(space=s, observer="visitor", viewId=op), 0)
    c.call(op, plugin="vistas.tickets", **({"enabled": False} if op == "plugin.set" else {}))
    editors(c, s, [STEPS])
    try:
        c.call("pointer", **stroke, phase="up", x=20, y=70)
    except ToolError as e:
        assert e.payload["err"] == "InvalidObservation", e
        REPORT[op] = e.payload["err"]
    else:
        raise AssertionError("A gesture survived removal of its editor")


def export(c, s, path):
    receipt = c.call("env.export", space=s, path=str(path), includePackages=True)
    required = {"vistas.day", "vistas.weekend"}
    assert set(receipt["packages"]) == required
    assert {p.name for p in (path / "Packages").iterdir()} == required
    folder = path / "Environments" / ENV
    meta = json.loads((folder / "environment.json").read_text())
    assert set(meta["plugins"]) == required
    files = {"environment.json": (folder / "environment.json").read_bytes()}
    for i in [1, 2, 3]:
        file = folder / "Compositions" / f"{i}.cut"
        files[file.name] = file.read_bytes()
        values = json.loads(files[file.name])["values"]
        assert values == c.call("read", space=s, id=i)["value"]
    REPORT["packages"] = sorted(required)
    return files


def replace(root):
    with Client(APP, mode="isolated") as c:
        s = open_env(c)
        check(c, s, "cut", 14, 7, 4)
        invalidate(c, s, "plugin.set")
        check(c, s, "disabled", 14, 7, 4)
    targets, rev = studio(root, "replacement", **DARK)
    _, b = surfaces(targets, STEPS)
    assert rev == 14
    _, rev = studio(root, "plus", point(b, .875, .75) + ";live:0.15", **DARK)
    assert rev == 15
    with Client(APP, mode="isolated") as c:
        s = open_env(c)
        check(c, s, "plus", 15, 7, 5)
        c.call("plugin.set", plugin="vistas.tickets", enabled=True)
        editors(c, s, [TICKETS, STEPS])
        before = export(c, s, root / "handoff")
        invalidate(c, s, "uninstall")
        check(c, s, "uninstallFirst", 15, 7, 5)
        c.call("uninstall", plugin="vistas.steps")
        editors(c, s, [])
        check(c, s, "uninstallBoth", 15, 7, 5)
        assert export(c, s, root / "fallback") == before
        REPORT["byteIdenticalAfterRemoval"] = sorted(before)
    targets, rev = studio(root, "fallback", **DARK)
    assert rev == 15 and not any(t["action"] == "editSurface" for t in targets)
    assert {"source/sat", "source/sun"} <= {t["id"] for t in targets if t["available"]}
    script = "id:source/sat;id:tab/inspector;live:0.10;id:reset/am;live:0.15"
    _, rev = studio(root, "form", script, **DARK)
    assert rev == 16
    with Client(APP, mode="isolated") as c:
        check(c, open_env(c), "genericForm", 16, 6, 5)


def run(root):
    packages = pack(root)
    install_services(APP, os.environ['CUTRANS_HOME'], SDK.parent / "Plugins")
    with Client(APP, mode="isolated") as c:
        dual(c, setup(c, packages))
    desktop(root)
    replace(root)
    os.environ["CUTRANS_HOME"] = str(root / "newUser")
    install_services(APP, os.environ['CUTRANS_HOME'], SDK.parent / "Plugins")
    with Client(APP, mode="isolated") as c:
        c.call("env.import", path=str(root / "handoff"), environment=ENV)
        s = open_env(c)
        editors(c, s, [])
        check(c, s, "cleanUser", 15, 7, 5)
        c.call("install", path=str(root / "steps.cti"))
        editors(c, s, [STEPS])
        check(c, s, "addedSteps", 15, 7, 5)
    targets, rev = studio(root, "reinstalled", **DARK)
    assert rev == 15
    surfaces(targets, STEPS)
    (PROOF / "report.json").write_text(json.dumps(REPORT, ensure_ascii=False, indent=2) + "\n")
    print("PASS", PROOF / "report.json")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as workspace:
        root = Path(workspace)
        os.environ["CUTRANS_HOME"] = str(root / "home")
        os.environ["TMPDIR"] = str(root)
        os.environ.pop("CUTRANS_RUNTIME", None)
        run(root)
