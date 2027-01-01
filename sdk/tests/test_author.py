"""Exercise Zig examples and manual snippets with only the public SDK."""
import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
from types import SimpleNamespace

SDK = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SDK))
import mock
import pack


def require(test, detail):
    if not test:
        raise AssertionError(detail)


def blocks(document, language):
    text = (SDK / "docs" / document).read_text(encoding="utf-8")
    return re.findall(r"```" + language + r"\n([\s\S]*?)\n```", text)


def package(work, manifest, source):
    folder = work / manifest["name"]
    folder.mkdir()
    (folder / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
    (folder / "plugin.zig").write_text(source + "\n", encoding="utf-8")
    return folder


def simulate(folder, *args):
    command = [sys.executable, "-B", SDK / "mock.py", folder, *args]
    return json.loads(subprocess.check_output(command, cwd=folder.parent, timeout=120))


def service(folder, name, payload):
    return simulate(folder, "--service", name, "--input", json.dumps(payload))["result"]


def frontend(work):
    # The ordinary JSON service endpoint never accepts a descriptor. Supply
    # a local, borrowed socket to the documented frontend callback directly.
    manifest = dict(abi=49, name="example.window", title="独立入口", services=["frontend"])
    folder = package(work, manifest, blocks("Frontends.md", "zig")[-1])
    lib, libs = mock.load_modules(work, folder, manifest, {}, manifest)
    args = SimpleNamespace(editor=None, draw=False)
    trial = mock.Trial(args, libs, {"service": "frontend"}, None, manifest, None, manifest, media=False)
    try:
        client, peer = socket.socketpair()
        with client, peer:
            peer.settimeout(5)
            descriptor = ctypes.c_int(client.fileno())
            endpoint = mock.Resource("ct.endpoint", ctypes.addressof(descriptor), 0, None, None)
            # Cross a receive buffer boundary, then end the reply on the wire.
            packet = b'{"result":"' + b"x"*4200 + b'"}\n'
            peer.sendall(packet)
            peer.shutdown(socket.SHUT_WR)
            value = trial.invoke(lib, "ct_service", trial.keep({"endpoint": endpoint, "args": []}))
            require(value == {}, value)
            client.shutdown(socket.SHUT_WR)
            with peer.makefile("rb") as reader:
                sent = reader.read()
            require(sent == b'{"op":"service.list","args":{}}\n', sent)
            return len(packet)
    finally:
        trial.close()


def canvas(work, dial, scale):
    editor = package(work, json.loads(blocks("Canvas.md", "json")[0]), blocks("Canvas.md", "zig")[0])
    args = ["--lib", dial, "--lib", scale, "--request", '{"width":400,"height":200,"scale":2}']
    light = simulate(editor, *args, "--draw")
    dark = simulate(editor, *args, "--draw", "--appearance", "dark")
    require(light["targets"] == dark["targets"] and light["result"] != dark["result"], (light, dark))
    target, = light["targets"]
    require(target["key"] == "/amount" and target["action"] == "drag", target)
    x, y = target["x"] + target["w"] / 2, target["y"] + target["h"] / 2
    require(abs(x - 100) < 1e-8 and abs(y - 110) < 1e-8, target)
    for end, expected in (("cancel", 0.25), ("up", 0.75)):
        pointer = [dict(phase="down", x=x+4, y=y), dict(phase="drag", x=x+204, y=y),
                   dict(phase="cancel") if end == "cancel" else dict(phase="up", x=x+204, y=y)]
        outcome = simulate(editor, *args, "--interact", json.dumps(pointer))
        require(outcome["result"]["values"]["amount"] == expected, outcome)
    return target


def monitor(work):
    manifest, = [m for m in map(json.loads, blocks("Editor.md", "json")) if m.get("name") == "demo.pulse"]
    folder = package(work, manifest, blocks("Editor.md", "zig")[0])
    request = dict(frames=8)
    source = simulate(folder, "--request", json.dumps(request))["result"]
    draw = simulate(folder, "--draw", "--request", json.dumps(dict(request, width=2, height=1)))
    audio = ["--draw", "--request", json.dumps(dict(request, signal="audio"))]
    solo = simulate(folder, *audio)
    muted = simulate(folder, *audio, "--view", '{"mute":true}')
    require(draw["result"]["image"]["bytes"] == 8 and draw["preview"] and solo["preview"], draw)
    require(source == draw["result"]["audio"] == solo["result"], (source, draw, solo))
    require(source["pcm"]["sha256"] == hashlib.sha256(struct.pack("<f", .125) + bytes(28)).hexdigest(), source)
    silence = muted["result"]["pcm"]
    require(silence["bytes"] == 32 and silence["sha256"] == hashlib.sha256(bytes(32)).hexdigest(), muted)
    # A silent view must not change a later projection. A negative start places
    # the impulse on the third sample, and a positive one skips it altogether.
    for start, offset in [(0, 0), (-2, 2), (1, None)]:
        expected = bytearray(32)
        if offset is not None:
            struct.pack_into("<f", expected, offset * 4, .125)
        result = simulate(folder, "--request", json.dumps(dict(request, t=start/48000)))["result"]
        require(result["pcm"]["sha256"] == hashlib.sha256(expected).hexdigest(), result)
    return dict(pcm=source["pcm"], muted=silence)


def run(work):
    scale, dial, desk = [shutil.copytree(SDK / "example" / name, work / name)
                         for name in ("demo.scale", "demo.dial", "demo.desk")]
    archives = {}
    for folder in (scale, dial, desk):
        require(not any(folder.rglob("*.c")) and not any(folder.rglob("*.m")), folder)
        archive = pack.build(folder, libraries=[scale] if folder == dial else [])
        archives[folder.name] = hashlib.sha256(archive).hexdigest()
    require(pack.build_options(scale, None)[0] == "portable64", "demo.scale target")
    require(hashlib.sha256(pack.build(scale, "portable64")).hexdigest() == archives[scale.name],
            "portable64 default and explicit target disagree")
    value = simulate(dial, "--lib", scale, "--request", '{"unit":"percent"}')["result"]
    require(value == {"fraction": 0.25, "reading": 25}, value)
    changed = simulate(dial, "--lib", scale, "--action", "set", "--args", '{"value":0.75}')["result"]
    require(changed == {"amount": 0.75}, changed)

    def body(width):
        root = service(desk, "gui", dict(width=width, height=620, id=1, route="edit", event="", dark=False))
        require("route" not in root and root["openRoute"] == "edit", root)
        bar, content = root["root"]["children"]
        require(bar["children"][-1]["command"] == {"op": "undo", "args": {}}, bar)
        return content

    narrow, wide = body(700), body(900)
    require(narrow["kind"] == "column" and wide["kind"] == "row", (narrow, wide))
    tools = [item["kind"] for item in wide["children"][0]["children"]]
    require(tools == ["monitor", "ruler", "transport"], tools)
    rect = service(desk, "canvas", dict(width=800, height=600, aspect=2))
    require(rect == dict(x=0, y=100, width=800, height=400), rect)
    for tree in (None, {"kind": "field", "path": "/amount"}):
        layout = service(desk, "schema", {"ui": tree})
        require(layout == {"layout": tree, "bounded": "slider"}, layout)

    pair_code, panel_code = blocks("Workspace.md", "zig")[:2]
    pair = package(work, json.loads(blocks("Workspace.md", "json")[0]), pair_code)
    views = service(pair, "gui", {})["root"]["children"]
    require([(v["viewId"], v["position"]["t"]) for v in views] == [("left", 0), ("right", 1.5)], views)
    panel = package(work, dict(abi=49, name="demo.form", title="面板", services=["schema"]),
                    'const ct = @import("cutrans");\n' + panel_code + '''
export fn ct_service(raw: *ct.CT, _: ct.Value) ct.Value {
    return dialPanel(.{ .raw = raw });
}''')
    group = service(panel, "schema", {})["layout"]
    require(group["kind"] == "group" and group["children"][1]["control"] == "slider", group)
    echo, shift = [package(work, json.loads(manifest), source)
                   for manifest, source in zip(blocks("Mock.md", "json"), blocks("Mock.md", "zig"))]
    require(service(echo, "demo.echo", None) is None, "JSON null")
    require(service(echo, "demo.which", []) == "demo.which", "service name")
    times = []
    for request in (dict(position=dict(t=12)), dict(position=dict(t=10), reverse=True)):
        result = simulate(shift, "--locate", "/source", "--values", '{"source":8}',
                          "--request", json.dumps(request))
        times.append(result["result"]["positions"][0]["position"]["t"])
    require(times == [10, 12], times)
    return dict(archives=archives, reading=value, edited=changed, tools=tools, canvas=rect,
                views=views, times=times, target=canvas(work, dial, scale), monitor=monitor(work),
                frontendReplyBytes=frontend(work))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.getenv("CUTRANS_SCRATCH_DIR")) as temp:
        print(json.dumps(run(Path(temp)), ensure_ascii=False, indent=2))
