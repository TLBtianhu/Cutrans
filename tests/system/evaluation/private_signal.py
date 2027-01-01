"""An opaque projection's 'signal' is private, even when its view outputs AV."""
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services


PLUGIN = r"""
#include "Cutrans.h"
CTV ct_render(CT *c, CTV values) {
    return c->get(c->request, "signal");
}
CTV ct_play(CT *c, CTV projection) {
    const char *side = c->text(projection);
    if (!side || strcmp(side, c->text(c->get(c->request, "signal"))))
        return c->fail(c, "Lost private field");
    CTV av = c->object(c), sound = c->object(c);
    void *p;
    CTV pcm = c->buffer(c, 4, &p);
    *(float *)p = !strcmp(side, "left") ? 0.25f : -0.25f;
    c->put(c, sound, "pcm", pcm);
    c->put(c, sound, "channels", c->num(c, 1));
    c->put(c, sound, "latency", c->num(c, 0));
    c->put(c, av, "audio", sound);
    c->put(c, av, "image", c->buffer(c, 4, &p));
    return av;
}
CTV ct_draw(CT *c, CTV values, CTV view) {
    return ct_play(c, c->preview(c));
}
"""


def check(host, runtime, work):
    sdk = shutil.copytree(Path(__file__).resolve().parents[3] / "sdk", work / "SDK")
    sys.path.insert(0, str(sdk))
    from client import Client

    name, fmt = "probe.private", "probe.channel"
    src = work / name
    src.mkdir()
    request = {"type": "object", "fields": {"signal": {"type": "string", "default": "left"}}}
    empty = {"type": "object", "fields": {}}
    editor = {"target": name, "as": "av", "title": "Meter", "schema": empty}
    manifest = dict(name=name, title=name, abi=49, schema=empty, projection=fmt,
                    formats={fmt: dict(present="opaque", request=request)},
                    player={"for": fmt, "as": "av"}, editors={"main": editor})
    (src / "plugin.json").write_text(json.dumps(manifest))
    (src / "plugin.c").write_text(PLUGIN)
    package = work / (name + ".cti")
    py = [sys.executable, "-B"]
    subprocess.run([*py, sdk / "pack.py", src, package], cwd=work, check=True)
    prepare_services(host, work / 'home', runtime=runtime)
    client = Client(host, home=work / "home", mode="isolated")
    client.env.update(CUTRANS_RUNTIME=str(runtime), HOME=str(work), TMPDIR=str(work) + "/")
    cases = []
    with client as c:
        c.call("install", path=str(package))
        s = c.call("blank")["space"]
        target = c.call("create", space=s, plugin=name)["id"]
        for signal in ("left", "audio", "image"):
            req = dict(signal=signal, width=1, height=1, frames=1, rate=48000)
            raw = c.call("observe", space=s, id=target, request=req)
            assert raw["transport"] == "opaque" and raw["summary"] == signal, raw
            assert raw["request"] == {"signal": signal}, raw
            for key, value, flags in (("player", name, ["--play"]),
                                      ("editor", name + "/main", ["--draw", "--editor", name + "/main"])):
                mock = json.loads(subprocess.check_output(
                    [*py, sdk / "mock.py", src, *flags, "--request", json.dumps(req)], cwd=work))
                assert set(mock["result"]) == {"image", "audio"}, mock
                out = c.call("observe", space=s, id=target, request=req, **{key: value})
                expected = dict(req, position={}) if key == "editor" else req
                assert out["request"] == expected and out["transport"] == "av", out
                assert base64.b64decode(out["image"]).startswith(b"\x89PNG")
                wav = base64.b64decode(out["audio"])
                assert struct.unpack("<f", wav[-4:])[0] == (0.25 if signal == "left" else -0.25)
                cases.append([signal, key])
    return dict(host=hashlib.sha256(host.read_bytes()).hexdigest(), fullAV=cases)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as temp:
        os.environ["TMPDIR"] = temp
        result = check(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), Path(temp))
        summary = json.dumps(result, indent=2)
        (Path(os.environ["CUTRANS_PROOF_DIR"]) / "private-signal.json").write_text(summary + "\n")
        print(summary)
