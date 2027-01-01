"""Resource choices through MCP and NanoUI. No business packages are used."""
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import wave
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services
from editing.local import Client, SDK, ToolError, obj
from automation import Pause
import disk


def pack(tmp, manifest, *, code="", deps=(), payload=None):
    src = tmp / manifest["name"]
    src.mkdir()
    (src / "plugin.json").write_text(json.dumps(manifest, ensure_ascii=False))
    if code:
        (src / "plugin.c").write_text(code)
    dest = tmp / (src.name + (".cti" if not payload else "-install"))
    cmd = [sys.executable, "-B", SDK / "pack.py", src, dest]
    for dep in deps:
        cmd.extend(["--lib", tmp / dep])
    if payload:
        cmd.extend(["--files", payload])
    subprocess.run(cmd, cwd=tmp, check=True, stdout=subprocess.DEVNULL)
    return str(dest)


def fixture(tmp):
    # One tiny red square as a deterministic test of image decoding.
    def block(tag, value):
        return struct.pack(">I", len(value)) + tag + value + struct.pack(">I", zlib.crc32(tag + value))

    data = tmp / "data"
    data.mkdir()
    png = (b"\x89PNG\r\n\x1a\n" + block(b"IHDR", struct.pack(">2I5B", 16, 16, 8, 2, 0, 0, 0))
           + block(b"IDAT", zlib.compress((b"\0" + b"\xf8\x40\x29" * 16) * 16)) + block(b"IEND", b""))
    (data / "tile.png").write_bytes(png)
    (data / "model.bin").write_bytes(b"ab")
    with wave.open(str(data / "sample.wav"), "wb") as file:
        file.setparams((1, 2, 48000, 1, "NONE", "NONE"))
        file.writeframes(b"\0\0")
    return data


def packages(tmp):
    fmt = "test.surface"
    plugin = "test.material"
    resource = dict(type="resource", format=fmt, title="表面")
    other = "test.light"
    owner = dict(abi=49, name=plugin, title="材料", formats={fmt: {"present": "value"}, other: {}},
                 schema=obj(face=resource), projection=fmt, ui=dict(kind="column", children=[
                     dict(kind="field", path="/face", control="menu"), dict(kind="action", name="bake")]),
                 actions=dict(bake=dict(title="烘焙", args=obj(face=dict(resource, required=True)))))
    code = '''#include "Cutrans.h"
CTV ct_render(CT *c, CTV input) { return input; }
CTV ct_action(CT *c, const char *op, CTV input, CTV args) {
    CTV out = c->clone(c, input);
    c->put(c, out, "face", c->get(args, "face"));
    return out;
}
'''
    archive = pack(tmp, owner, code=code)
    one = dict(abi=49, name="test.tiles", title="样品", requires=[plugin], exports={
        "red": dict(format=fmt, title="釉面", path="model.bin", avatar="tile.png",
                    description="红色釉面", preview="sample.wav"),
        "studio": dict(format=other, title="灯光", path="model.bin"),
    })
    two = dict(abi=49, name="test.ground", title="土样", requires=[plugin],
               exports={"clay": dict(format=fmt, title="釉面", path="model.bin")})
    payload = fixture(tmp)
    return [archive, *(pack(tmp, p, deps=(plugin,), payload=payload) for p in (one, two))]


def open_menu(desktop, host, env, tmp, proof, target, revision):
    """Availability can change even when the CUT revision stays put."""
    disable, enable = Pause(tmp), Pause(tmp)
    script = ["resize:862x560", "live:0.2", "id:tab/inspector", "id:field/face",
              "live:0.1", disable.step, "live:0.2", f"targets:{tmp}/hidden.json",
              f"snap:{proof}/choice-hidden.png", enable.step, "live:0.2",
              f"targets:{tmp}/restored.json"]
    command = [desktop, "--studio", "--silent", "--environment", "objects", "--id", str(target),
               f"--nanoui-snapshot={proof}/choice-restored.png", "--nanoui-script=" + ";".join(script)]
    process = subprocess.Popen(command, cwd=tmp, env=env, stdout=subprocess.PIPE, text=True)
    try:
        disable.wait(process)
        reader = Client(host, home=env["CUTRANS_HOME"], mode="attach")
        reader.env.update(env)
        with reader as c:
            space, = (s["space"] for s in c.call("env.list")["spaces"] if s["environment"] == "objects")
            labels = {}
            for gate, enabled, step in [(disable, False, "hidden"), (enable, True, "restored")]:
                if enabled:
                    gate.wait(process)
                c.call("plugin.set", plugin="test.tiles", enabled=enabled)
                result = c.call("candidates", space=space, id=target, path="/face")
                assert result["revision"] == revision
                labels[step] = [row["label"] for row in result["items"]]
                gate.resume()
        output, _ = process.communicate(timeout=30)
        assert process.returncode == 0
    except BaseException:
        process.kill()
        process.communicate()
        raise
    state = json.loads(output)
    assert state["revision"] == revision and state["menuReads"] == 3, state
    assert labels["hidden"] == ["无", "釉面"] and len(labels["restored"]) == 3
    for step, expected in labels.items():
        rows = json.loads((tmp / (step+".json")).read_bytes())
        actual = [row["label"] for row in rows if row["id"].startswith("option/face/")]
        assert actual == expected, (step, actual, expected)
    return dict(revision=revision, menuReads=state["menuReads"], **labels)


def check(desktop, host, runtime, tmp):
    home = tmp / "profile"
    env = dict(os.environ, HOME=str(tmp), TMPDIR=str(tmp) + "/", CUTRANS_HOME=str(home), CUTRANS_RUNTIME=str(runtime))
    owner, tiles, ground = packages(tmp)
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    report = {}
    saved = home / "Environments/objects"

    def check_busy(c, space, plugin, reason):
        try:
            c.call("uninstall", plugin=plugin)
        except ToolError as exc:
            detail = exc.payload["message"]
            assert exc.payload["err"] == reason and "objects" in detail and space in detail, exc.payload
            report[reason] = detail
        else:
            raise AssertionError("uninstalled a package in use")

    prepare_services(host, home, env=env)
    client = Client(host, home=home, mode="isolated")
    client.env.update(env)
    with client as c:
        c.call("install", path=owner)
        c.call("env.create", environment="objects")
        s = c.call("open", environment="objects")["space"]
        target = c.call("create", space=s, plugin="test.material")["id"]
        rev = c.call("env.flush", space=s)
        before = disk.stamp(saved)
        q = dict(space=s, id=target, path="/face")

        def items(**form):
            r = c.call("candidates", **q, **form)
            assert r["kind"] == "resource"
            return r["items"]

        none = dict(value="", label="无")
        assert items() == [none] and items(action="bake") == []
        c.call("install", path=tiles)
        red = dict(label="釉面", value="test.tiles/red", format="test.surface", description="红色釉面",
                   avatar="tile.png", preview="sample.wav")
        assert items() == [none, red], items()
        c.call("install", path=ground)
        clay = dict(value="test.ground/clay", label="釉面 · @test.ground/clay", format="test.surface")
        red["label"] += " · @test.tiles/red"
        assert items() == [none, clay, red] and items(action="bake") == [clay, red], items()
        assert disk.stamp(saved) == before
        report["query"] = items()

        def select(value):
            return c.call("patch", space=s, id=target, patches=[dict(op="replace", path="/face", value=value)])

        for invalid in ("test.tiles/absent", "test.tiles/studio"):
            try:
                select(invalid)
            except ToolError as e:
                report[invalid] = e.payload["err"]
            else:
                raise AssertionError(invalid)
        rev = select(clay["value"])["revision"]
        c.call("env.flush", space=s)
        assert set(disk.read(saved)["packages"]) == {"test.material", "test.ground"}
        check_busy(c, s, "test.ground", "PackageInUse")

    report["live"] = open_menu(desktop, host, env, tmp, proof, target, rev)
    for theme, script, value, edits in (
        ("dark", "id:field/face;live:0.15", clay["value"], 0),
        ("light", "id:field/face;live:0.12;id:option/face/test.tiles%2Fred;live:0.1", red["value"], 1),
    ):
        image = proof / ("resource-choice-" + theme + ".png")
        cmd = [desktop, "--environment", "objects", "--id", str(target),
               f"--nanoui-snapshot={image}", "--nanoui-script=" + script]
        if theme == "dark":
            cmd.append("--nanoui-dark")
        output = json.loads(subprocess.check_output(cmd, env=env, cwd=tmp, timeout=45))
        controls = {row["label"]: row["value"] for row in output["controls"]}
        state = disk.read(saved)
        rev += edits
        assert state["revision"] == rev == output["revision"], output
        assert state["comps"][str(target)]["values"]["face"] == value
        assert controls["表面"] == next(r["label"] for r in report["query"] if r["value"] == value), controls
        if not edits:
            assert set(controls) >= {r["label"] for r in report["query"]}, controls
        report[theme] = dict(controls=controls, revision=rev, value=value)
    assert set(disk.read(saved)["packages"]) == {"test.material", "test.tiles"}
    with Client(host, home=home, mode="isolated") as c:
        s = c.call("open", environment="objects")["space"]
        original = c.call("state", space=s)
        assert original["comps"][str(target)]["values"]["face"] == red["value"]
        select("")
        c.call("env.flush", space=s)
        assert set(disk.read(saved)["packages"]) == {"test.material"}
        check_busy(c, s, "test.tiles", "PackageInHistory")
    (proof / "resource-choices.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print("Resource menu passed installation, filtering, duplicate names, optional and required values, locking, NanoUI and MCP")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as scratch:
        paths = [Path(arg).resolve() for arg in sys.argv[1:]]
        os.environ["CUTRANS_RUNTIME"] = str(paths[2])
        check(*paths, Path(scratch))
