"""Run with the SDK directory as argument inside a managed development task."""
import base64
from hashlib import sha256
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
SDK = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(SDK))
from client import Client, ToolError, install_services

BIN = SDK.parent / "Cutrans 0.49.app" / "Contents" / "MacOS"
HEADLESS = BIN / "cutrans-headless"
GUI = BIN / "cutrans"
PLUGINS = SDK.parent / "Plugins"
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])
MCP = "sample.desk.mcp"
ENV = "同屏实验"
PROBE = "sample.level"
SAMPLE = dict(width=160, height=32, frames=64, rate=48000, t=0)
report = {}


def install(tmp):
    sources = {}
    paths = []
    for unit in ("mcp", "probe"):
        src = HERE / unit
        for f in (src / "plugin.c", src / "plugin.json"):
            sources[str(f.relative_to(HERE))] = sha256(f.read_bytes()).hexdigest()
        path = tmp / (unit + ".cti")
        subprocess.run([sys.executable, "-B", SDK / "pack.py", src, path], cwd=tmp,
                       check=True, timeout=180)
        paths.append(path)
    report["sources"] = sources
    lines = "".join(json.dumps(dict(op="install", args=dict(path=str(p)))) + "\n" for p in paths)
    result = subprocess.run([HEADLESS, "run", "--isolated"], input=lines, capture_output=True,
                            text=True, check=True, timeout=45)
    installed = [json.loads(line) for line in result.stdout.splitlines()]
    assert [r.get("name") for r in installed] == [MCP, PROBE], installed


def protocol():
    # Send the entire transcript at once, so an unexpected silent reply cannot block this test.
    def packet(rid, method, **params):
        return json.dumps(dict(jsonrpc="2.0", id=rid, method=method, params=params))
    lines = [
        packet("hello", "initialize", protocolVersion="2025-11-25", clientInfo={"name": "qa", "version": "1"}, capabilities={}),
        '{"jsonrpc":"2.0","method":"notifications/initialized"}',
        '{"jsonrpc":"2.0","method":"other/notification"}',
        packet(0, "ping"),
        "{",
        '{"id":true,"jsonrpc":"2.0","method":"ping"}',
        packet("missing", "desk/missing"),
        packet(4, "tools/call", name="state", arguments=[]),
        packet(5, "desk/seek", seconds=4),
        packet(6, "tools/call", name="env.list"),
        packet("ok", "ping"),
    ]
    raw = subprocess.run([HEADLESS, "mcp", "--isolated"], input="\n".join(lines) + "\n",
                         capture_output=True, text=True, timeout=45, check=True)
    received = [json.loads(line) for line in raw.stdout.splitlines()]
    assert all(row["jsonrpc"] == "2.0" for row in received), received
    assert [row["id"] for row in received] == ["hello", 0, None, None, "missing", 4, 5, 6, "ok"], received
    assert received[0]["result"]["serverInfo"]["name"] == MCP
    assert received[1]["result"] == received[-1]["result"] == {}
    assert received[-2]["result"]["content"][0]["type"] == "text"
    errors = [row["error"]["code"] for row in received if "error" in row]
    assert errors == [-32700, -32600, -32601, -32602, -32602], received
    report["rpc"] = dict(errors=errors, silentNotifications=len(lines)-len(received), recovered=True)


def media(c, target, level, custom):
    args = dict(**target, request=SAMPLE)
    if custom:
        result = c.request("desk/observe", **args)
    else:
        result = c.request("tools/call", name="observe", arguments=args)
    assert not result.get("isError"), result
    blocks = {block["type"]: block for block in result["content"]}
    assert set(blocks) == {"text", "image", "audio"}, list(blocks)
    header = json.loads(blocks["text"]["text"])
    image = base64.b64decode(blocks["image"]["data"], validate=True)
    sound = base64.b64decode(blocks["audio"]["data"], validate=True)
    assert image.startswith(b"\x89PNG\r\n\x1a\n")
    assert struct.unpack_from(">II", image, 16) == (160, 32)
    assert sound[:4] == b"RIFF" and sound[8:12] == b"WAVE"
    pcm = sound.index(b"data") + 8
    assert struct.unpack_from("<64f", sound, pcm) == (level,) + (0.,) * 63
    copy = c.call("frame.get", space=target["space"], frame=header["frame"], delivery={"encoding": "rgba"})
    rgba = base64.b64decode(copy["rgba"], validate=True)
    lit = int(160 * level)
    assert rgba == (bytes([34, 193, 165, 255])*lit + bytes([23, 34, 55, 255])*(160-lit))*32
    return dict(level=level, png=sha256(image).hexdigest(), wav=sha256(sound).hexdigest(),
                rgba=sha256(rgba).hexdigest())


def saved(c, space):
    c.call("env.flush", space=space)
    status = c.call("env.status", space=space)
    assert status["revision"] == status["savedRevision"] and not status["pending"] and not status["error"]
    return status["revision"]


def expect_error(c, name, **args):
    try:
        c.call(name, **args)
    except ToolError as err:
        return err.payload["err"]
    raise AssertionError("Expected rejection of " + name)


def prepare(home):
    with Client(HEADLESS, home=home, mode="isolated") as c:
        assert c.server["serverInfo"]["name"] == MCP
        assert {p["name"] for p in c.call("service.list", service="mcp")["services"]} == {MCP}
        names = {t["name"] for t in c.tools()}
        assert {"observe", "pointer", "patch", "view.attach", "view.update"} <= names
        report["tools"] = len(names)
        assert "desk/seek" in c.request("desk/describe")["methods"]
        c.call("env.create", environment=ENV)
        space = c.call("open", environment=ENV)["space"]
        i = c.call("create", space=space, plugin=PROBE)["id"]
        target = dict(space=space, id=i)
        rev = saved(c, space)
        error = expect_error(c, "write", **target, values=dict(level=2), revision=rev)
        assert error == "AboveMaximum", error
        assert saved(c, space) == rev
        report["schemaError"] = error
        report["initialRevision"] = rev
        report["initial"] = media(c, target, 0.25, custom=False)
        return i


def wait_for(check, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        result = check()
        if result:
            return result
        time.sleep(0.06)
    raise TimeoutError(str(check))


def same_view(home, i):
    # CUT edit and first seek are performed by the GUI before connecting.
    with Client(HEADLESS, home=home, mode="attach") as c:
        assert c.server["serverInfo"]["name"] == MCP
        space, = [s["space"] for s in c.call("env.list")["spaces"] if s["environment"] == ENV]
        target = dict(space=space, id=i)
        v, = [v for v in c.call("view.list", space=space)["views"] if v["id"] == i]
        key = {k: v[k] for k in ("space", "observer", "viewId")}
        v = c.call("view.attach", **key)
        assert v["connections"] == 2 and v["position"]["t"] == 2.5, v
        before = c.call("read", **target, path="/level")
        assert before["value"] == 0.5 and before["revision"] == report["initialRevision"] + 1, before
        c.call("frame.watch", space=space, enabled=True)
        updated = c.request("desk/seek", **key, generation=v["generation"], seconds=4.25)
        assert not updated.get("isError"), updated
        assert json.loads(updated["content"][0]["text"])["position"]["t"] == 4.25
        assert expect_error(c, "view.update", **key, generation=v["generation"], position={"t": 0}) == "StaleView"
        assert saved(c, space) == before["revision"]
        report["gui"] = dict(**key, time=v["position"]["t"], revision=before["revision"], connections=v["connections"])
        report["fromGui"] = media(c, target, 0.5, custom=True)
        editor = dict(**key, id=i, editor=PROBE+"/bar", request=dict(width=160, height=32, t=4.25))
        shot = c.call("observe", **editor)
        stroke = dict(**key, observation=shot["observation"])
        c.call("pointer", **stroke, phase="down", x=80, y=16)
        c.call("pointer", **stroke, phase="drag", x=120, y=16)
        c.call("pointer", **stroke, phase="cancel")
        assert c.call("read", **target, path="/level") == before
        shot = c.call("observe", **editor)
        stroke["observation"] = shot["observation"]
        c.call("pointer", **stroke, phase="down", x=80, y=16)
        c.call("pointer", **stroke, phase="drag", x=120, y=16)
        c.call("pointer", **stroke, phase="up", x=120, y=16)
        rev = saved(c, space)
        assert rev == before["revision"] + 1
        report["afterMCP"] = media(c, target, 0.75, custom=False)
        report["mcpRevision"] = rev
        def shown():
            return next((f for f in c.call("frame.list", space=space)["frames"]
                         if f["desktop"] and f["observer"] == key["observer"] and f["viewId"] == key["viewId"]
                         and f["id"] == i and f["revision"] == rev and f["request"]["t"] == 4.25), None)
        frame = wait_for(shown, 2.5)
        report["desktopFrame"] = {k: frame[k] for k in ("id", "observer", "viewId", "request", "revision", "desktop")}
        c.call("frame.watch", space=space, enabled=False)
        c.call("view.detach", **key)
    with Client(HEADLESS, home=home, mode="attach") as c:
        again = c.call("view.attach", **key)
        assert again["position"]["t"] == 4.25 and again["connections"] == 2, again
        assert saved(c, space) == rev
        report["reattached"] = True


def desktop(home, tmp, i):
    ready = tmp / "targets.json"
    script = ";".join(["resize:1040x720", f"id:composition/{i}", "id:tab/cut", "id:cut/text",
                       "chord:cmd+a", 'type:{"level":0.5}', "id:cut/commit", "id:tab/stage",
                       "id:transport/seek", "type:2.5", "key:enter", "live:0.4",
                       f"targets:{ready}", "live:5"])
    command = [GUI, "--studio", "--silent", "--environment", ENV,
               "--nanoui-snapshot=" + str(tmp / "stage.png"), "--nanoui-script=" + script]
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as app:
        try:
            wait_for(lambda: ready.exists() or app.poll() is not None, 15)
            if ready.exists():
                same_view(home, i)
        finally:
            try:
                out, err = app.communicate(timeout=12)
            except subprocess.TimeoutExpired:
                app.kill()
                out, err = app.communicate()
            if app.returncode:
                print(out[-1200:], err[-1200:])
        assert app.returncode == 0 and ready.exists(), (out, err)
        (PROOF / "stage.png").write_bytes((tmp / "stage.png").read_bytes())


def switch(home, tmp, i):
    for n, provider in enumerate(["ct.mcp", MCP]):
        os.environ["CUTRANS_PROVIDERS"] = json.dumps({"mcp":provider})
        with Client(HEADLESS, home=home, mode="isolated") as c:
            name = c.server["serverInfo"]["name"]
            assert (name == MCP) == (provider == MCP), name
            space = c.call("open", environment=ENV)["space"]
            target = dict(space=space, id=i)
            revision = saved(c, space)
            assert revision == report["mcpRevision"]
            assert c.call("read", **target, path="/level")["value"] == 0.75
            assert media(c, target, 0.75, custom=False) == report["afterMCP"]
            receipt = c.call("env.export", space=space, path=str(tmp / f"export-{n}"), includePackages=True)
            assert MCP not in str(receipt["packages"]) and "ct.mcp" not in str(receipt["packages"])
            report.setdefault("reopened", []).append(dict(provider=provider, server=name, revision=revision,
                                                         packages=receipt["packages"]))


def main(tmp):
    home = tmp / "user"
    os.environ.update(CUTRANS_HOME=str(home), CUTRANS_PROVIDERS=json.dumps({"mcp":MCP}))
    install(tmp)
    protocol()
    report["dependencies"] = install_services(HEADLESS, home, PLUGINS, services=["gui", "encode.png", "encode.wav"])
    i = prepare(home)
    desktop(home, tmp, i)
    install_services(HEADLESS, home, PLUGINS, services="mcp")
    switch(home, tmp, i)
    text = json.dumps(report, ensure_ascii=False, indent=2)
    (PROOF / "report.json").write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as temp:
        main(Path(temp))
