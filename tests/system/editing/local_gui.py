"""Install independent object, editor and provider packages and use their menus."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services
from editing.local import SDK, Client, fixtures, obj, rows, track
import disk


def package(tmp):
    path = tmp / "test.bus"
    path.mkdir()
    name = "test.signal"
    fields = obj(input=dict(type="ref", format=name),
                 slot=dict(type="member", source="input", collection="slots"),
                 sample=dict(type="asset"), slots=rows())
    manifest = dict(abi=49, name=path.name, title="Bus", projection=name,
                    formats={name: dict(present="value", collections={"slots": dict(title="Slots")})},
                    publish=dict(slots=dict(path="/slots")), schema=fields)
    (path / "plugin.json").write_text(json.dumps(manifest))
    (path / "plugin.c").write_text('#include "Cutrans.h"\nCTV ct_render(CT *c, CTV values) {return values;}\n')
    archive = tmp / "bus.cti"
    subprocess.run([sys.executable, "-B", SDK / "pack.py", path, archive],
                   cwd=tmp, check=True, stdout=subprocess.DEVNULL)
    return archive


def check(exe, host, runtime, tmp):
    home = tmp / "profile"
    env = dict(os.environ, HOME=str(tmp), TMPDIR=str(tmp) + "/",
               CUTRANS_HOME=str(home), CUTRANS_RUNTIME=str(runtime))
    prepare_services(host, home, env=env)
    client = Client(host, home=home, mode="isolated")
    client.env.update(env)
    with client as c:
        for archive in [*fixtures(tmp), package(tmp)]:
            c.call("install", path=str(archive))
        c.call("env.create", environment="local")
        space = c.call("open", environment="local")["space"]

        def bus(**values):
            return c.call("create", space=space, plugin="test.bus", values=values)["id"]

        first = bus(slots=[{"$id": "x", "name": "Chorus"}])
        second = bus(slots=[{"$id": "x", "name": "Verse"}])
        receiver = bus(input=first, slot="x")
        consumer = bus(input=receiver)
        bus(input=consumer)
        scene = c.call("create", space=space, plugin="test.timeline",
                       values=dict(tracks=[track("a"), track("b")]))["id"]
        raw = tmp / "phrase.raw"
        raw.write_bytes(b"phrase")
        sound = c.call("asset.import", space=space, path=str(raw))["id"]
        revision = c.call("state", space=space)["revision"]

    report = {}
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    doc = home / "Environments/local"

    def step(label, target, script, *, edits=0, keep=False):
        nonlocal revision
        def stamp():
            return disk.stamp(doc)
        before = stamp()
        image = (proof if keep else tmp) / ("local-" + label + ".png")
        cmd = [exe, "--environment", "local", "--id", str(target), "--nanoui-dark",
               f"--nanoui-snapshot={image}", "--nanoui-script=" + script]
        output = json.loads(subprocess.check_output(cmd, env=env, cwd=tmp, timeout=45))
        controls = {row["label"]: row["value"] for row in output["controls"]}
        if not edits:
            assert stamp() == before, label
        revision += edits
        state = disk.read(doc)
        assert output["revision"] == state["revision"] == revision, (label, controls)
        report[label] = dict(revision=revision, wrote=bool(edits), controls=controls)
        return controls, state["comps"][str(target)]["values"]

    view = "click:编辑器;id:menu/inspectors/test.inset/canvas;click:视图参数;"
    choose = "click:pick / track;click:Track · @a;click:pick / clip;click:Clip · @same;click:pick / note;click:a.n;"
    change = "click:pick / track;click:Track · @b;"
    chosen, _ = step("view", scene, view + choose, keep=True)
    assert chosen["pick / note"] == "a.n", chosen
    cleared, _ = step("view-parent", scene, view + choose + change)
    assert cleared["pick / track"] == "Track · @b" and cleared["pick / clip"] == "无", cleared
    assert cleared["pick / note"] == "请先选择上级"
    fresh, _ = step("reopened", scene, view)
    assert fresh["pick / track"] == "无"
    draft = "click:Inspect;" + choose + change
    action, _ = step("action", scene, draft)
    assert action["pick / clip"] == "请选择" and action["pick / note"] == "请先选择上级", action
    run = draft + "click:pick / clip;click:Clip · @same;click:pick / note;click:b.n;click:执行"
    _, values = step("action-commit", scene, run, edits=1)
    assert values["result"] == "b.n"
    select = "click:track;click:Track · @a;click:clip;click:Clip · @same;click:note;click:a.n"
    before = revision
    _, values = step("logic", scene, select, edits=3)
    assert revision == before + 3 and values["pick"] == {"track": "a", "clip": "same", "note": "n"}
    _, values = step("logic-parent", scene, "click:track;click:Track · @b", edits=1)
    assert values["pick"] == {"track": "b", "clip": "", "note": ""}
    refs, _ = step("inputs", receiver, "click:input", keep=True)
    assert {k for k in refs if k.startswith("#")} == {f"#{first} · Bus", f"#{second} · Bus"}, refs
    _, values = step("change-source", receiver, f"click:input;click:#{second} · Bus", edits=1)
    assert values["input"] == second and values["slot"] == ""
    _, values = step("member", receiver, "click:slot;click:Verse", edits=1)
    assert values["slot"] == "x"
    _, values = step("asset", receiver, f"click:sample;click:#{sound} · phrase.raw", edits=1)
    assert values["sample"] == sound
    (proof / "local-gui32.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print("Passed", ", ".join(report))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as scratch:
        check(*(Path(arg).resolve() for arg in sys.argv[1:]), Path(scratch))
