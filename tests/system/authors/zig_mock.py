#!/usr/bin/env python3
"""Exercise an isolated copy of the SDK with only Python and Zig on the execution path."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]


def isolate(work, sdk):
    zig = Path(shutil.which(os.environ.get("ZIG", "zig"))).resolve()
    python = Path(sys.executable).resolve()
    scratch, home, empty = (work / s for s in ("scratch", "home", "empty"))
    for path in (scratch, home, empty):
        path.mkdir()
    env = dict(os.environ, HOME=str(home), ZIG=str(zig), PATH=str(empty),
               ZIG_LOCAL_CACHE_DIR=str(work / "cache-local"), ZIG_GLOBAL_CACHE_DIR=str(work / "cache-global"),
               CUTRANS_SCRATCH_DIR=str(scratch), TMPDIR=str(scratch))
    for name in ("PYTHONPATH", "PYTHONHOME", "SDKROOT", "DEVELOPER_DIR", "CC", "CXX", "CUTRANS_HOME"):
        env.pop(name, None)
    command = [python, "-B", sdk / "mock.py"]
    if sys.platform == "darwin":
        # Allow only the Python interpreter, Zig and helpers Zig built into the task caches.
        # A system Python can itself live under CommandLineTools.
        developer = "/Library/Developer"
        if str(python).startswith(developer):
            developer += "/CommandLineTools/SDKs"
        profile = f"""(version 1)
            (allow default)
            (deny process-exec)
            (allow process-exec (literal "{python}") (literal "{zig}")
                (subpath "{env['ZIG_LOCAL_CACHE_DIR']}") (subpath "{env['ZIG_GLOBAL_CACHE_DIR']}")
                (regex #"/Python[.]app/Contents/MacOS/Python$"))
            (deny file-read* (subpath "{developer}") (subpath "/Applications/Xcode.app")
                (subpath "{ROOT}"))
            (allow file-read* (subpath "{work}"))
            (deny file-write* (subpath "{sdk}"))
        """
        command = ["/usr/bin/sandbox-exec", "-p", profile, *command]
    return command, env


def image(guides):
    on = bytes([22, 188, 153, 255])
    off = bytes([33, 42, 58, 255])
    mid = bytes([255, 216, 99, 255])
    pixels = on * 2 + off * 2 + (mid if guides else off) + off * 3
    return {"bytes": len(pixels), "sha256": hashlib.sha256(pixels).hexdigest()}


def package(work, name, manifest, unit, body):
    path = work / name
    path.mkdir()
    spec = {"abi": 49, "name": name, "title": name, **manifest}
    (path / "plugin.json").write_text(json.dumps(spec))
    (path / unit).write_text(body)
    return path


def exercise(work):
    sdk = shutil.copytree(ROOT / "sdk", work / "作者 SDK")
    command, env = isolate(work, sdk)
    dial = sdk / "example/demo.dial"
    scale = sdk / "example/demo.scale"
    accepted, rejected = [], []

    def run(*args, source=dial, libs=(scale,), reject=None):
        options = [item for path in libs for item in ("--lib", path)]
        proc = subprocess.run([*command, source, *options, *args], cwd=work, env=env,
                              capture_output=True, text=True, timeout=180)
        assert not any((work / "scratch").iterdir()), "mock files survived child exit"
        if reject:
            assert proc.returncode == 1 and not proc.stdout, proc
            error = json.loads(proc.stderr.splitlines()[-1])["error"]
            assert reject in error, error
            rejected.append(reject)
            return
        assert proc.returncode == 0, proc.stderr
        body = json.loads(proc.stdout)
        accepted.append(body["entry"])
        return body

    assert run()["result"] == {"reading": 0.25, "fraction": 0.25}
    percent = ("--request", '{"unit":"percent"}')
    assert run(*percent)["result"] == {"reading": 25, "fraction": 0.25}
    assert run("--action", "set", "--args", '{"value":0.55}')["result"] == {"amount": 0.55}
    run("--action", "set", "--args", '{"value":1.1}', reject="args/value")
    run("--request", '{"unit":"unknown"}', reject="request/unit")
    run(libs=(), reject="demo.scale")
    run(libs=(scale, scale), reject="重复")
    frame = ("--request", '{"width":8,"height":1}')
    assert run("--play", *frame)["result"] == image(False)
    draw = run("--draw", *frame)
    assert draw["preview"] and draw["editor"] == "demo.dial/main" and draw["result"] == image(True)
    assert run("--draw", "--view", '{"guides":false}', *frame)["result"] == image(False)
    gesture = [{"phase": "down", "x": 40, "y": 2}, {"phase": "drag", "x": 120, "y": 2}]
    for last, expected in (({"phase": "up", "x": 160, "y": 2}, 0.8), ({"phase": "cancel"}, 0.25)):
        reply = run("--request", '{"width":200,"height":16}', "--interact", json.dumps([*gesture, last]))
        assert reply["result"] == {"values": {"amount": expected}, "view": {"guides": True},
                                   "cancelled": last["phase"] == "cancel"}

    # Link a Zig wrapper into the composition and its C implementation into the wrapper.
    adapter = package(work, "demo.scale", {"requires": ["test.math"], "link": ["test.math"]}, "plugin.zig",
                      "extern fn times(a:f64,b:f64) f64;\n"
                      "export fn dial_scale(a:f64,b:f64) f64 { return times(a,b); }")
    math = package(work, "test.math", {}, "plugin.c", "double times(double x,double y) { return x*y; }")
    run(libs=(adapter,), reject="test.math")
    assert run(*percent, libs=(adapter, math))["result"]["reading"] == 25

    # A direct requires without link must resolve through CT.symbol.
    consumer = package(work, "test.symbol", {
        "requires": ["demo.scale"], "projection": "test.value", "formats": {"test.value": {"present": "value"}},
        "schema": {"type": "object", "fields": {"x": {"type": "number", "default": 3}}},
    }, "plugin.c", """
        typedef double (*Scale)(double, double);
        CTV ct_render(CT *c, CTV v) {
            double x=c->number(c->get(v,"x"));
            if (x < 0) return c->fail(c,"negative input");
            CT *bound = NULL;
            Scale scale=(Scale)c->symbol(c,"demo.scale","dial_scale",&bound);
            if (!scale || !bound) return c->fail(c,"missing scale binding");
            CTV out=c->object(c);
            c->put(c,out,"product",c->num(c,scale(x,4)));
            return out;
        }
    """)
    assert run(source=consumer)["result"] == {"product": 12}
    run("--values", '{"x":-1}', source=consumer, reject="negative input")
    run(source=consumer, libs=(), reject="demo.scale")
    return dict(python=sys.version.split()[0], zig=subprocess.check_output([env["ZIG"], "version"], text=True).strip(),
                platform=sys.platform, macos_sandbox=sys.platform == "darwin", empty_path=True, cold_cache=True,
                accepted=accepted, rejected=rejected, player=image(False), editor=image(True))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as temporary:
        report = exercise(Path(temporary))
    path = Path(os.environ["CUTRANS_PROOF_DIR"]) / "zig-mock.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(f"SDK mock: {len(report['accepted'])} calls, {len(report['rejected'])} expected failures. {path}")
