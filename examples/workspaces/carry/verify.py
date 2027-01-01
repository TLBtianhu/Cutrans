"""Scenario 7: carry one saved composition graph across two frontend stacks."""
from base64 import b64decode
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from zipfile import ZipFile

SOURCE = Path(__file__).resolve().parent
RELEASE = Path(sys.argv[1] if len(sys.argv) > 1 else "out/releases/Cutrans 0.46 · 构建 109").resolve()
SDK = RELEASE / "SDK"
BIN = RELEASE / "Cutrans 0.46.app/Contents/MacOS"
HOST, DESKTOP = BIN / "cutrans-headless", BIN / "cutrans"
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])
SCENE = "晚渡"
SERVICES = ("schema", "canvas", "gui", "mcp")
CUSTOM = {s: f"carry.{s}" for s in SERVICES}
BUSINESS = ["carry.sky", "carry.shore"]
REQUEST = {"width": 416, "height": 234, "t": 2.375}
sys.path.insert(0, str(SDK))
from client import Client, install_services


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def identity():
    archive = RELEASE / "Cutrans-SDK-0.46.zip"
    with ZipFile(archive) as z:
        for relative in ("api/Cutrans.h", "api/Workspace.h", "client.py", "pack.py"):
            member = "SDK/" + relative
            assert z.read(member) == (SDK / relative).read_bytes()
    return dict(desktop=digest(DESKTOP), host=digest(HOST), sdk=digest(archive))


def selected(reply):
    pins = {p["service"]: p["name"] for p in reply["providers"] if p["selected"]}
    return {s: pins[s] for s in SERVICES}


def run(*args, **kwargs):
    proc = subprocess.run(args, text=True, capture_output=True, timeout=150, **kwargs)
    if proc.returncode:
        raise RuntimeError((args, proc.returncode, proc.stderr[-2000:], proc.stdout[-1500:]))
    return proc.stdout


def command(op, **args):
    data = json.dumps({"op": op, "args": args})
    reply = json.loads(run(HOST, "run", "--isolated", input=data + "\n"))
    if "err" in reply:
        raise RuntimeError((op, args, reply))
    return reply


def available():
    return selected(command("service.list"))


def pack(temp):
    packages = {}
    for name in BUSINESS + list(CUSTOM.values()):
        path = temp / (name + ".cti")
        lib = ["--lib", SOURCE / "carry.sky"] if name == "carry.shore" else []
        run(sys.executable, "-B", SDK / "pack.py", SOURCE / name, path, *lib)
        packages[name] = path
    return packages


def install(packages, names):
    for name in names:
        assert command("install", path=str(packages[name]))["name"] == name


def uninstall(pins):
    for service in ("gui", "mcp", "schema", "canvas"):
        command("uninstall", plugin=pins[service])
    remaining = {p["name"] for p in command("service.list")["providers"]}
    assert not remaining.intersection(pins.values()), remaining


def use(pins):
    os.environ["CUTRANS_PROVIDERS"] = json.dumps(pins)
    assert available() == pins


def client():
    return Client(HOST, home=os.environ["CUTRANS_HOME"], mode="isolated")


def create():
    with client() as c:
        c.call("env.create", environment=SCENE)
        space = c.call("open", environment=SCENE)["space"]
        upstream = c.call("create", space=space, plugin="carry.sky", title="天光")
        downstream = c.call("create", space=space, plugin="carry.shore", title="归舟",
                            values={"source": upstream["id"]}, revision=upstream["revision"])
        c.call("env.flush", space=space)
        return [upstream["id"], downstream["id"]]


def files(path):
    return {str(p.relative_to(path)): digest(p) for p in sorted(path.rglob("*")) if p.is_file()}


def projection(c, space, target, t=REQUEST["t"]):
    r = c.call("observe", space=space, id=target, stats=True,
               request=dict(REQUEST, t=t), delivery={"encoding": "rgba"})
    pixels = b64decode(r["rgba"], validate=True)
    assert len(pixels) == REQUEST["width"] * REQUEST["height"] * 4
    assert set(pixels[3::4]) == {255}
    return sha256(pixels).hexdigest(), sorted(x["id"] for x in r["stats"]["samples"])


def snapshot(temp, name, pins, ids, hashes):
    destination = temp / ("export-" + name)
    with client() as c:
        assert selected(c.call("service.list")) == pins
        info = c.server["serverInfo"]
        assert (info["name"] == "carry.mcp") == (pins["mcp"] == CUSTOM["mcp"])
        assert c.request("ping") == {}
        assert {"observe", "write", "env.export"} <= {x["name"] for x in c.tools()}
        space = c.call("open", environment=SCENE)["space"]
        saved = c.call("env.flush", space=space)
        status = c.call("env.status", space=space)
        assert not status["pending"] and not status["error"], status
        revision = status["revision"]
        assert revision == saved["savedRevision"] == status["savedRevision"]
        values = [c.call("read", space=space, id=i, revision=revision)["value"] for i in ids]
        assert values[1]["source"] == ids[0]
        samples = [projection(c, space, i) for i in ids]
        assert samples[0][1] == [ids[0]] and samples[1][1] == sorted(ids), samples
        assert samples[0][0] != samples[1][0]
        assert projection(c, space, ids[1], t=0.0)[0] != samples[1][0]
        export = c.call("env.export", space=space, path=str(destination), includePackages=True)
        assert export["revision"] == revision and export["packages"] == hashes
    disk = Path(os.environ["CUTRANS_HOME"]) / "Environments" / SCENE
    mirror = destination / "Environments" / SCENE
    manifest = json.loads((disk / "environment.json").read_bytes())
    assert manifest["plugins"] == hashes and manifest["revision"] == revision, manifest
    assert manifest["format"] == "cutrans.environment/1"
    expected = {str(i): digest(disk / "Compositions" / f"{i}.cut") for i in ids}
    assert manifest["compositions"] == expected
    for i, plugin, value in zip(ids, BUSINESS, values):
        cut = json.loads((disk / "Compositions" / f"{i}.cut").read_bytes())
        assert cut["plugin"] == plugin and cut["values"] == value, cut
    original = files(disk)
    assert original == files(mirror), (original, files(mirror))
    assert {p.name for p in (destination / "Packages").iterdir() if p.is_dir()} == set(BUSINESS)
    data = dict(revision=revision, values=values, disk=original, exportPackages=export["packages"],
                packageFiles=files(destination / "Packages"), dependencies=manifest["plugins"],
                rgba=[x[0] for x in samples], evaluationIds=[x[1] for x in samples])
    return {"name": name, "providers": pins, "mcp": info, "work": data}


def attach_to_window(args, targets, pins, ids, baseline):
    # "targets" is written after the active composition and its controls are visible.
    p = subprocess.Popen(args, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        deadline = monotonic() + 45
        while not targets.exists():
            if p.poll() is not None or monotonic() > deadline:
                raise RuntimeError(("desktop did not show its targets", p.poll()))
            sleep(0.04)
        with Client(HOST, home=os.environ["CUTRANS_HOME"], mode="attach") as c:
            spaces = c.call("env.list")["spaces"]
            space, = [r["space"] for r in spaces if r["environment"] == SCENE]
            assert selected(c.call("service.list")) == pins
            assert c.call("env.status", space=space)["revision"] == baseline["revision"]
            pixels, sources = projection(c, space, ids[1])
            assert pixels == baseline["rgba"][1] and sources == sorted(ids)
            c.call("frame.watch", space=space, enabled=True)
            deadline = monotonic() + 1.5
            while True:
                frames = c.call("frame.list", space=space)["frames"]
                current = next((f for f in frames if f["desktop"] and f["id"] == ids[1]
                                and f["request"]["t"] == REQUEST["t"] and f["revision"] == baseline["revision"]), None)
                if current:
                    break
                if monotonic() > deadline:
                    raise RuntimeError(("desktop frame missing", frames))
                sleep(0.04)
            shown = c.call("frame.get", space=space, frame=current["frame"], delivery={"encoding":"rgba"})
            c.call("frame.watch", space=space, enabled=False)
            raw = b64decode(shown["rgba"], validate=True)
            request = dict(REQUEST, width=shown["width"], height=shown["height"])
            probe = c.call("observe", space=space, id=ids[1], request=request,
                           stats=True, delivery={"encoding":"rgba"})
            assert raw == b64decode(probe["rgba"], validate=True)
            info = dict(server=c.server["serverInfo"], space=space, rgba=pixels,
                        revision=baseline["revision"], providers=pins, desktopRequest=request,
                        desktopAndMcpRgba=sha256(raw).hexdigest())
        raw, err = p.communicate(timeout=30)
        if p.returncode:
            raise RuntimeError((err, raw))
        return raw, info
    finally:
        if p.poll() is None:
            p.terminate()
            p.communicate(timeout=15)


def desktop(temp, name, ids, custom=False, edit=False, narrow=False, attach=None):
    targets = temp / (name + ".json")
    form = temp / (name + "-form.json")
    shot = PROOF / (name + ".png")
    steps = ["resize:820x700" if narrow else "resize:1200x760"]
    sky, boat = ids
    if edit:
        steps += [f"id:composition/{sky}"]
        if not custom:
            steps += ["id:tab/inspector"]
        steps += ["id:field/night"]
        if custom:
            steps += ["id:undo", "id:redo"]
    steps += [f"id:composition/{boat}"]
    if custom:
        steps += ["id:carry/code", "id:carry/compose"]
    else:
        steps += ["id:tab/inspector", f"targets:{form}"]
        if name == "only-schema":
            steps += [f"snap:{PROOF / 'schema-form.png'}"]
        steps += ["id:tab/stage"]
    steps += ["id:transport/seek", f"type:{REQUEST['t']}", "key:enter",
              "live:0.4", f"targets:{targets}"]
    if attach:
        steps.append("live:5")
    flags = ["--nanoui-dark"] if custom and not narrow else []
    args = [DESKTOP, "--studio", "--silent", "--environment", SCENE, *flags,
            "--nanoui-script=" + ";".join(steps), "--nanoui-snapshot=" + str(shot)]
    if attach:
        raw, attached = attach_to_window(args, targets, CUSTOM, ids, attach)
    else:
        raw, attached = run(*args), None
    report = json.loads(raw)
    assert report["id"] == boat and not report.get("layoutIssue") and report["time"] == REQUEST["t"], report
    target_list = json.loads(targets.read_bytes())
    targets_by_id = {r["id"]: r for r in target_list}
    image = targets_by_id["image/stage"]
    assert image["pixels"]["w"] > 0 and image["pixels"]["h"] > 0
    bounds = targets_by_id["bounds/image/stage"]["pixels"]
    ratio = 0.92 if name == "only-canvas" or name.startswith("independent") else 1
    for dimension in ("w", "h"):
        assert abs(bounds[dimension]*ratio-image["pixels"][dimension]) <= 1
    if custom:
        assert report["route"] == "carry/compose"
        assert "field/sail" in targets_by_id and "field/source" in targets_by_id
    else:
        assert "tab/stage" in targets_by_id
        form_fields = {r["id"] for r in json.loads(form.read_bytes())}
        assert {"field/sail", "field/source"} <= form_fields, form_fields
    return dict(file=shot.name, sha256=digest(shot), attached=attached,
                steps=[s for s in steps if not s.startswith(("targets:", "snap:"))],
                id=report["id"], t=report["time"], revision=report["revision"], route=report.get("route"),
                layoutIssue=report.get("layoutIssue"), image=image["pixels"],
                bounds=bounds)


def edit_via_mcp(ids, pins, value):
    with client() as c:
        assert selected(c.call("service.list")) == pins
        space = c.call("open", environment=SCENE)["space"]
        target = dict(space=space, id=ids[1])
        initial = c.call("read", **target)
        assert initial["value"]["sail"] != value
        original, _ = projection(c, space, ids[1])
        changed = c.call("write", **target, revision=initial["revision"],
                         values=dict(initial["value"], sail=value))
        after, _ = projection(c, space, ids[1])
        assert original != after
        undone = c.call("undo", space=space, revision=changed["revision"])
        assert projection(c, space, ids[1])[0] == original
        redone = c.call("redo", space=space, revision=undone["revision"])
        assert projection(c, space, ids[1])[0] == after
        assert c.call("env.flush", space=space)["savedRevision"] == redone["revision"]
        return [initial["revision"], changed["revision"], undone["revision"], redone["revision"]]


def verify(temp):
    home = temp / "profile"
    os.environ.update(CUTRANS_HOME=str(home), CUTRANS_PROVIDERS="{}", TMPDIR=str(temp))
    os.environ.pop("CUTRANS_RUNTIME", None)
    for binary in (HOST, DESKTOP):
        run("codesign", "--verify", "--strict", binary)
    build = identity()
    packages = pack(temp)
    hashes = {n: json.loads(packages[n].read_bytes())["sha256"] for n in BUSINESS}
    service_dir = RELEASE / "Plugins"
    install_services(HOST, home, service_dir, services=SERVICES)
    factory = available()
    install(packages, BUSINESS)
    ids = create()
    snapshots, windows, writes = [], [], []

    def check(name, pins):
        snap = snapshot(temp, name, pins, ids, hashes)
        snapshots.append(snap)
        return snap["work"]

    initial = check("initial", factory)
    windows.append(desktop(temp, "factory-edit", ids, edit=True))
    first = check("factory-gui", factory)
    assert first["values"][0]["night"] and first["revision"] == initial["revision"] + 1
    assert all(a != b for a, b in zip(initial["rgba"], first["rgba"]))
    writes.append(edit_via_mcp(ids, factory, False))
    baseline = check("factory-mcp", factory)
    assert baseline["rgba"][0] == first["rgba"][0] and baseline["rgba"][1] != first["rgba"][1]

    install(packages, CUSTOM.values())
    for service in SERVICES:
        mixed = dict(factory, **{service: CUSTOM[service]})
        use(mixed)
        windows.append(desktop(temp, "only-" + service, ids, custom=(service == "gui")))
        assert check("only-" + service, mixed) == baseline
    use(CUSTOM)
    windows.append(desktop(temp, "independent", ids, custom=True, attach=baseline))
    assert check("independent-open", CUSTOM) == baseline
    uninstall(factory)
    windows.append(desktop(temp, "independent-narrow", ids, custom=True, narrow=True))
    assert check("independent-only", CUSTOM) == baseline
    box = command("service.call", service="canvas", input={"width":1000, "height":600, "aspect":2})
    assert box["value"] == {"x":40, "y":70, "width":920, "height":460}
    windows.append(desktop(temp, "independent-edit", ids, custom=True, edit=True))
    second = check("independent-gui", CUSTOM)
    assert not second["values"][0]["night"] and second["revision"] == baseline["revision"] + 3
    assert all(a != b for a, b in zip(baseline["rgba"], second["rgba"]))
    writes.append(edit_via_mcp(ids, CUSTOM, True))
    final = check("independent-mcp", CUSTOM)
    assert final["rgba"] == initial["rgba"] and final["values"] == initial["values"]

    os.environ["CUTRANS_PROVIDERS"] = "{}"
    install_services(HOST, home, service_dir, services=SERVICES)
    use(factory)
    uninstall(CUSTOM)
    windows.append(desktop(temp, "restored", ids))
    assert check("factory-return", factory) == final
    assert identity() == build
    return dict(scenarios=[7], **build, ok=True,
                request=REQUEST, compositionIds=ids, snapshots=snapshots, windows=windows,
                canvasAt1000x600=box["value"], mcpWriteUndoRedoRevisions=writes,
                equalWork=[["factory-mcp", *("only-" + s for s in SERVICES),
                            "independent-open","independent-only"],
                           ["independent-mcp","factory-return"]])


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assertions are required")
    with TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as directory:
        report = verify(Path(directory))
    (PROOF / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print("carry89 OK", report["equalWork"])
