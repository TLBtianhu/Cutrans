"""Exercise arena.* against one public SDK and its matching signed desktop."""
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
RELEASE = Path(sys.argv[1]).resolve()
SDK = RELEASE / "SDK"
BINS = RELEASE / "Cutrans 0.49.app" / "Contents" / "MacOS"
HOST = BINS / "cutrans-headless"
DESK = BINS / "cutrans"
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])
ENV = "接班"
sys.path.insert(0, str(SDK))
from client import Client, install_services, ToolError
from desktop import desktop


def build(tmp):
    packages = []
    for name in ("arena.beams", "arena.rig", "arena.cue"):
        path = tmp / (name + ".cti")
        deps = ["--lib", packages[0]] if packages else []
        subprocess.run([sys.executable, "-B", SDK / "pack.py", HERE / name, path, *deps],
                       cwd=tmp, check=True, timeout=120)
        packages.append(path)
    return packages


def new(name, plugin, title, **values):
    return {"op": "create", "as": name, "plugin": plugin, "title": title, "values": values}


def lamp(key, percent):
    return {"$id": key, "name": "面光", "percent": percent}


def seed(c, packages):
    for path in packages:
        assert c.call("install", path=str(path))["name"] == path.stem
    c.call("env.create", environment=ENV)
    s = c.call("open", environment=ENV)["space"]
    rev = c.call("env.status", space=s)["revision"]
    steps = [
        new("day", "arena.rig", "日场", lamps=[lamp("left", 80), lamp("right", 60)]),
        new("night", "arena.rig", "夜场", lamps=[lamp("left", 40), lamp("right", 96)]),
        new("house", "arena.cue", "开场", input={"$ref":"day"}, spot="left", trim=50),
        new("scene", "arena.cue", "独白", input={"$ref":"house"}, spot="right", trim=25),
        new("bow", "arena.cue", "谢幕", input={"$ref":"day"}, spot="right", trim=50),
    ]
    trial = c.call("transaction", space=s, revision=rev, steps=steps, preview=True)
    assert trial["revision"] == rev
    done = c.call("transaction", space=s, revision=rev, steps=steps)
    assert done["ids"] == trial["ids"]
    assert done["revision"] == rev + 1
    assert measure(c, s, done["ids"]["scene"]) == {"left": 40, "right": 15}
    assert flush(c, s) == done["revision"]
    return done["ids"]


def flush(c, s):
    saved = c.call("env.flush", space=s)
    status = c.call("env.status", space=s)
    assert saved["savedRevision"] == status["savedRevision"] == status["revision"]
    assert status["error"] is None and not status["pending"]
    return status["revision"]


def replace(path, value):
    return dict(op="replace", path=path, value=value)


def edit(i, path, value):
    return dict(op="patch", id=i, patches=[replace(path, value)])


def rejected(c, command, expected, **kwargs):
    try:
        c.call(command, **kwargs)
    except ToolError as e:
        assert e.payload["err"] == expected, e.payload
        print(command, e.payload)
        return e.payload
    raise AssertionError(f"{command} succeeded unexpectedly")


def measure(c, s, i, spot="", chain=None):
    out = c.call("observe", space=s, id=i, request={"spot": spot}, stats=chain is not None)
    if chain is not None:
        assert not out["stats"]["truncated"]
        samples = sorted(out["stats"]["samples"], key=lambda x: -x["depth"])
        assert [(x["id"], x["request"]["spot"]) for x in samples] == [(n, spot) for n in chain]
    rows = out["value"]["spots"]
    readings = {row["key"]: row["percent"] for row in rows}
    assert len(readings) == len(rows)
    return readings


def check_editing(c, ids, report, folder):
    s = c.call("open", environment=ENV)["space"]
    day, night, house, scene, bow = (ids[k] for k in ("day", "night", "house", "scene", "bow"))
    rev = flush(c, s)
    assert rev == report["desktop"]["revisions"][-1]
    assert measure(c, s, scene) == {"right": 22, "left": 46}
    assert measure(c, s, bow) == {"right": 44, "left": 92}
    items = c.call("catalog", id=scene, space=s, collection="spots")["items"]
    assert [x["$id"] for x in items] == ["right", "left"]
    report["scopes"] = {}
    for which, target, source in (("scene", scene, house), ("bow", bow, day)):
        candidate = c.call("candidates", space=s, id=target, path="/spot")
        assert candidate["scope"] == f"#{source}/spots"
        assert candidate["items"] == [dict(value=k, label="面光 · @" + k) for k in ("right", "left")]
        report["scopes"][which] = candidate["scope"]
    opts = c.call("capabilities", id=day, space=s, revision=rev)
    assert any(x["plugin"] == "arena.cue" and x["insertable"] and x["forwards"] == ["spots"]
               for x in opts["consumers"])
    report["catalog"] = items
    diff = {}
    for spot in ("left", "right"):
        test = c.call("preview", id=day, space=s, revision=rev, target=scene,
                      request={"spot": spot}, compare=True, patches=[replace("/lamps/@right/percent", 64)])
        diff[spot] = test["comparison"]["changed"]
    assert diff == {"left": False, "right": True}
    report["affectedSamples"] = diff

    steps = [
        new("solo", "arena.cue", "独白收光", input=house, spot="left", trim=50),
        {"op":"rebind", "id":scene, "path":"/input", "from":house, "to":"solo"},
        edit(scene, "/spot", "right"),
    ]
    plan = dict(space=s, revision=rev, steps=steps)
    next_id = (folder / "next").read_bytes()
    preview = c.call("transaction", **plan, preview=True)
    assert preview["revision"] == rev == flush(c, s)
    assert preview["ids"]["solo"] == int(next_id)
    assert (folder / "next").read_bytes() == next_id
    assert measure(c, s, scene)["left"] == 46
    # A parallel note can merge. A competing replacement of that note cannot.
    note = c.call("patch", space=s, id=scene, revision=rev, patches=[replace("/note", "灯位确认")])
    report["noteConflict"] = rejected(c, "patch", "Conflict", space=s, id=scene, revision=rev,
                                      patches=[replace("/note", "待核对")])
    assert flush(c, s) == note["revision"]
    done = c.call("transaction", **plan)
    assert done["ids"] == preview["ids"]
    solo = done["ids"]["solo"]
    assert done["revision"] == rev + 2 and solo == int(next_id)
    chain = [day, house, solo, scene]
    after = measure(c, s, scene, chain=chain)
    assert after == {"left": 23, "right": 22}
    assert measure(c, s, scene, "left", chain=chain) == {"left": 23}
    assert measure(c, s, bow) == {"left": 92, "right": 44}
    assert c.call("read", space=s, id=scene)["value"]["note"] == "灯位确认"
    undone = c.call("undo", space=s, revision=done["revision"])
    assert measure(c, s, scene) == {"left": 46, "right": 22}
    assert c.call("read", space=s, id=scene)["value"]["input"] == house
    report["removedByUndo"] = rejected(c, "read", "MissingComposition", space=s, id=solo)
    redo = c.call("redo", space=s, revision=undone["revision"])
    assert measure(c, s, scene, chain=chain) == after
    assert c.call("read", space=s, id=scene)["value"]["input"] == solo
    report["insertion"] = dict(chain=chain, output=after,
        revisions=[rev, note["revision"], done["revision"], undone["revision"], redo["revision"]])

    rev = redo["revision"]
    impact = c.call("impact", space=s, id=house, path="/input", revision=rev)["affected"]
    assert {(x["id"], x["path"], x["value"]) for x in impact} == {
        (house, "/spot", "left"), (solo, "/spot", "left"), (scene, "/spot", "right")}
    report["affected"] = impact
    assert {x["$id"] for x in c.call("catalog", space=s, id=night, collection="spots")["items"]} == {"left", "right"}
    switch = [edit(house, "/input", night), edit(house, "/spot", "left"), edit(solo, "/spot", "left")]
    report["missingAck"] = rejected(c, "transaction", "RebindRequired",
                                    space=s, revision=rev, steps=switch, preview=True)
    assert flush(c, s) == rev and measure(c, s, scene) == after
    switch.append(edit(scene, "/spot", "right"))
    change = dict(space=s, revision=rev, steps=switch)
    assert c.call("transaction", **change, preview=True)["revision"] == rev
    changed = c.call("transaction", **change)["revision"]
    assert changed == rev + 1
    report["staleMember"] = rejected(c, "patch", "Conflict", space=s, id=scene, revision=rev,
                                     patches=[replace("/spot", "left")])
    assert measure(c, s, scene, chain=[night, house, solo, scene]) == {"left": 10, "right": 24}
    assert measure(c, s, bow) == {"left": 92, "right": 44}
    report["switched"] = dict(revision=changed, scene=measure(c, s, scene), bow=measure(c, s, bow))
    assert flush(c, s) == changed
    return solo


def verify(tmp):
    home = tmp / "user"
    packages = build(tmp)
    services = install_services(HOST, home, RELEASE / "Plugins", services=["mcp", "gui"])
    report = dict(services=services, packages={p.name: sha256(p.read_bytes()).hexdigest() for p in packages})
    with Client(HOST, home=home, mode="isolated") as c:
        ids = seed(c, packages)
    report["desktop"] = desktop(DESK, HOST, home, ENV, PROOF, ids,
                                [lamp("left", 92), lamp("right", 60)])
    folder = home / "Environments" / ENV
    with Client(HOST, home=home, mode="isolated") as c:
        ids["solo"] = check_editing(c, ids, report, folder)
    report["ids"] = ids
    offline(home, folder, ids, report)
    (PROOF / "handoff.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    print("PASS", PROOF / "handoff.json")


def offline(home, folder, ids, report):
    scene, house, night = (ids[k] for k in ("scene", "house", "night"))
    cuts = folder / "Compositions"
    origin = cuts / f"{house}.cut"
    table = folder / "environment.json"
    before = table.read_bytes()
    original = origin.read_bytes()
    invalid = json.loads(original)
    invalid["values"]["input"] = ids["day"]
    text = json.dumps(invalid, ensure_ascii=False)
    origin.write_text(text)
    with Client(HOST, home=home, mode="isolated") as c:
        report["offlineSource"] = rejected(c, "open", "RebindRequired", environment=ENV)
    assert table.read_bytes() == before and origin.read_text() == text
    origin.write_bytes(original)

    rig = cuts / f"{night}.cut"
    valid = json.loads(rig.read_bytes())
    lamps = valid["values"]["lamps"]
    lamps.reverse()
    assert lamps[0]["$id"] == "right"
    lamps[0]["percent"] = 72
    rig.write_text(json.dumps(valid, ensure_ascii=False))
    with Client(HOST, home=home, mode="isolated") as c:
        s = c.call("open", environment=ENV)["space"]
        rev = flush(c, s)
        assert rev == json.loads(before)["revision"] + 1
        assert json.loads(before)["memberOrigins"] == json.loads(table.read_bytes())["memberOrigins"]
        assert measure(c, s, scene) == {"left": 10, "right": 18}
        assert measure(c, s, ids["bow"]) == {"left": 92, "right": 44}
        report["diskEdit"] = dict(revision=rev, output=measure(c, s, scene))
        path = "/lamps/@right/percent"
        accepted = c.call("patch", space=s, id=night, revision=rev, patches=[replace(path, 76)])
        report["lampConflict"] = rejected(c, "patch", "Conflict", space=s, id=night,
                                           revision=rev, patches=[replace(path, 81)])
        assert c.call("read", space=s, id=night, path=path)["value"] == 76
        assert flush(c, s) == accepted["revision"]
        assert measure(c, s, scene)["right"] == 19
        source_revision = c.call("undo", space=s, revision=accepted["revision"])["revision"]
        assert measure(c, s, scene)["right"] == 18
        c.call("env.create", environment="巡演")
        dest = c.call("open", environment="巡演")["space"]
        # Use a different numbering sequence for the receiving crew.
        destination = c.call("transaction", space=dest, revision=flush(c, dest), steps=[
            new("hold" + str(i), "arena.rig", "预留") for i in range(max(ids.values()))])
        out = c.call("env.copy", **{"space":dest, "from":s, "sourceRevision":source_revision,
                     "revision":destination["revision"], "roots":[scene, house]})
        mapping = out["map"]
        assert len(mapping) == 4 and set(mapping.values()).isdisjoint(ids.values())
        chain = [mapping[str(ids[k])] for k in ("night", "house", "solo", "scene")]
        assert measure(c, dest, chain[-1], chain=chain) == {"left": 10, "right": 18}
        assert flush(c, dest) == out["revision"] and flush(c, s) == source_revision
        report["copiedChain"] = chain
    with Client(HOST, home=home, mode="isolated") as c:
        dest = c.call("open", environment="巡演")["space"]
        assert measure(c, dest, chain[-1], chain=chain) == {"left": 10, "right": 18}
        copied = c.call("candidates", space=dest, id=chain[-1], path="/spot")
        assert copied["scope"] == f"#{chain[-2]}/spots"
        s = c.call("open", environment=ENV)["space"]
        assert flush(c, s) == source_revision and measure(c, s, scene) == {"left": 10, "right": 18}
        fresh = c.call("candidates", space=s, id=scene, path="/spot")
        assert fresh["scope"] == f"#{ids['solo']}/spots"
        assert fresh["items"] == copied["items"]
        report["scopes"].update(copied=copied["scope"], reopened=fresh["scope"])
        report["reopen"] = dict(revision=source_revision, output=measure(c, s, scene))
    targets = home.parent / "lamp-options.json"
    script = (f"resize:840x600;id:composition/{scene};id:tab/inspector;id:field/spot;"
              f"id:filter/spot;type:right;targets:{targets};snap:{PROOF / 'lamp-options.png'};"
              "key:escape;id:tab/stage;live:0.3")
    result = subprocess.run([DESK, "--studio", "--silent", "--environment", ENV, "--nanoui-dark",
                             f"--nanoui-script={script}", f"--nanoui-snapshot={PROOF / 'reopen.png'}"],
                            env=dict(os.environ, CUTRANS_HOME=str(home)), capture_output=True,
                            timeout=20, text=True, check=True)
    status = json.loads(result.stdout.splitlines()[-1])
    assert status["id"] == scene and status["revision"] == source_revision
    controls = {item["id"]: item for item in json.loads(targets.read_bytes())}
    selected = controls[f"option/spot:{fresh['scope']}/right"]
    label = next(r["label"] for r in fresh["items"] if r["value"] == "right")
    assert selected["selected"] and selected["label"] == controls["field/spot"]["value"] == label
    report["lampChoice"] = dict(label=label, target=selected["id"])
    report["desktopReopen"] = dict(id=status["id"], revision=status["revision"])


if __name__ == "__main__":
    with TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmpdir:
        verify(Path(tmpdir))
