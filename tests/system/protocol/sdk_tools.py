#!/usr/bin/env python3
"""Exercise the standalone SDK with a pre-existing author object in the working directory."""
import argparse
import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

C_PLUGIN = r"""
#include "Cutrans.h"
CTV ct_render(CT *c, CTV v) { return v; }
CTV ct_draw(CT *c, CTV v, CTV view) {
    size_t w=c->number(c->get(c->request,"width")), h=c->number(c->get(c->request,"height"));
    void *bytes;
    return c->buffer(c, w*h*4, &bytes);
}
CTV ct_interact(CT *c, CTV v, CTV view, CTV event, CTV gesture) {
    CTV reply=c->object(c), next=c->clone(c,v);
    if (!reply || !next) return NULL;
    c->put(c,next,"x",c->get(event,"x"));
    c->put(c,next,"y",c->get(event,"y"));
    if (!strcmp(c->text(c->get(event,"phase")),"up"))
        c->put(c,next,"pressure",c->get(event,"pressure"));
    c->put(c,reply,"values",next);
    return reply;
}
"""

ZIG_PLUGIN = """
const ct = @import("cutrans");
const V = ct.Value;
export fn ct_render(_: *ct.CT, v: V) V { return v; }
export fn ct_draw(raw: *ct.CT, _: V, _: V) V {
    const c = ct.Call{ .raw = raw };
    const width: usize = @intFromFloat(c.number(raw.request, "width"));
    const height: usize = @intFromFloat(c.number(raw.request, "height"));
    return (c.buffer(width * height * 4) orelse return null).value;
}
export fn ct_interact(raw: *ct.CT, v: V, _: V, event: V, _: V) V {
    const c = ct.Call{ .raw = raw };
    const reply = c.object() orelse return null;
    const next = c.clone(v) orelse return null;
    c.put(next, "x", c.get(event, "x"));
    c.put(next, "y", c.get(event, "y"));
    if (c.matches(event, "phase", "up")) c.put(next, "pressure", c.get(event, "pressure"));
    c.put(reply, "values", next);
    return reply;
}
"""


def stamp(path):
    stat = path.stat()
    return stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, path.read_bytes()


def exercise(sdk, work, language, source):
    name = "probe." + language
    caller = work / ("作者 " + language)
    plugin, output = caller / name, caller / "out"
    plugin.mkdir(parents=True)
    output.mkdir()
    fields = {k: {"type": "number"} for k in ("x", "y", "pressure")}
    manifest = dict(abi=46, name=name, title="落笔", formats={name: {"present": "value"}}, projection=name,
                    schema=dict(type="object", fields=fields), editors={"main": {
                        "target": name, "title": "落笔", "as": "image", "pointer": True,
                        "schema": {"type": "object", "fields": {}}}})
    (plugin / "plugin.json").write_text(json.dumps(manifest))
    (plugin / ("plugin." + language)).write_text(source)
    protected = {}
    for folder in (caller, plugin, output):
        path = folder / "a.o"
        path.write_bytes(b"author object\0" + folder.name.encode())
        protected[path] = stamp(path)
    env = dict(os.environ, HOME=str(work), TMPDIR=str(work), CUTRANS_SCRATCH_DIR=str(work),
               ZIG_LOCAL_CACHE_DIR=str(work / "local"), ZIG_GLOBAL_CACHE_DIR=str(work / "global"))

    def invoke(tool, *args, reject=False):
        proc = subprocess.run([sys.executable, "-B", sdk / tool, name, *args], cwd=caller,
                              env=env, capture_output=True, text=True, timeout=180)
        for path, before in protected.items():
            if before != stamp(path):
                raise AssertionError(f"{tool} changed {path}")
        if reject:
            assert proc.returncode == 1 and not proc.stdout and json.loads(proc.stderr.splitlines()[-1])["error"], proc
            return
        assert proc.returncode == 0, proc.stderr
        return proc.stdout

    invoke("pack.py", "out/probe.cti")
    archive = json.loads((output / "probe.cti").read_bytes())
    assert json.loads(archive["manifest"]) == manifest and base64.b64decode(archive["bitcode"], validate=True)
    initial = dict(x=1, y=2, pressure=0.5)
    assert json.loads(invoke("mock.py", "--values", json.dumps(initial)))["result"] == initial

    def stroke(*events, reject=False):
        data = invoke("mock.py", "--values", json.dumps(initial), "--request", '{"width":100,"height":50}',
                      "--interact", json.dumps(events), reject=reject)
        if not reject:
            return json.loads(data)["result"]

    down = dict(phase="down", x=10, y=7, pressure=0.125)
    drag = dict(phase="drag", x=73.5, y=31.25, pressure=0.625)
    outside = dict(phase="drag", x=100, y=2, pressure=0.875)
    up = dict(phase="up", x=7, y=-1, pressure=0.25)
    # Only the up event writes pressure. Ignoring the final event cannot pass.
    result = stroke(down, drag, outside, up)
    assert not result["cancelled"] and result["values"] == dict(x=73.5, y=31.25, pressure=0.625), result
    cancelled = stroke(down, drag, outside, {"phase": "cancel"})
    assert cancelled["cancelled"] and cancelled["values"] == initial, cancelled
    stroke(dict(down, x=100), dict(up, y=40), reject=True)
    stroke(dict(down, pressure=-0.01), dict(up, y=40), reject=True)
    stroke(down, dict(drag, pressure=1.01), dict(up, y=40), reject=True)
    print(f"{language}: pack, mock, a.o preservation, outside release, cancel and three rejections passed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk", type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as folder:
        work = Path(folder).resolve()
        sdk = shutil.copytree(args.sdk.resolve(), work / "SDK")
        exercise(sdk, work, "c", C_PLUGIN)
        exercise(sdk, work, "zig", ZIG_PLUGIN)


if __name__ == "__main__":
    main()
