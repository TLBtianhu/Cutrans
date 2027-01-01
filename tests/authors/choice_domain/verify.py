"""Exercise the public action capability in a fresh profile and a real desktop."""
import base64
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time


HERE = Path(__file__).resolve().parent
REL = Path(sys.argv[1]).resolve()
SDK = REL / "SDK"
APP = REL / "Cutrans 0.49.app/Contents/MacOS"
HOST = APP / "cutrans-headless"
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"]).resolve()
CONTRACT, SWATCH, TWILL, CELL = "textile.contract", "textile.swatch", "textile.twill", "textile.cell"
ENV = "织样试验"
GENERATION = 1_500_000_000
FLOAT = 4
OFFSET = 11

sys.path.insert(0, str(SDK))
from client import Client, ToolError, install_services
from automation import Pause


def build(tmp, report):
    sources = {}
    for line in (HERE / "source.sha256").read_text().splitlines():
        expected, file = line.split()
        sources[file] = sha256((HERE / file).read_bytes()).hexdigest()
        assert sources[file] == expected, file
    report["sources"] = sources
    hashes = {}
    for name in CONTRACT, SWATCH, TWILL, CELL:
        cti = tmp / (name + ".cti")
        deps = [] if name == CONTRACT else ["--lib", tmp / (CONTRACT + ".cti")]
        subprocess.run([sys.executable, "-B", SDK / "pack.py", HERE / name, cti, *deps],
                       cwd=tmp, check=True)
        hashes[name] = sha256(cti.read_bytes()).hexdigest()
    report["archives"] = hashes


def reference(source, setting, offset):
    if source == TWILL:
        stripes = ("1" * setting + "0" * setting) * 24
        rows = []
        for y in range(24):
            half = stripes[y:y+12]
            row = half + half[::-1]
            rows.append(row[-offset:] + row[:-offset])
        return "".join(rows)
    assert source == CELL
    # Look up the 3-bit neighborhood directly. Reduce the generation index
    # by the full period of this finite state machine once the pattern repeats.
    row = tuple(int(i == offset) for i in range(24))
    seen = {}
    rows = []
    while row not in seen:
        seen[row] = len(rows)
        rows.append("".join(map(str, row)))
        row = tuple((30 >> (4 * row[x - 1] + 2 * row[x] + row[(x + 1) % 24])) & 1
                    for x in range(24))
    start = seen[row]
    period = len(rows) - start
    return "".join(rows[i if i < start else start + (i - start) % period]
                   for i in range(setting, setting + 24))


def expected(source, setting, offset=OFFSET):
    return dict(source=source, setting=setting, offset=offset, reverse=False,
                grid=reference(source, setting, offset))


def verify_image(c, target, value):
    actual = c.call("read", **target)
    assert actual["value"] == value, actual
    shot = c.call("observe", **target, request=dict(width=24, height=24), delivery=dict(encoding="rgba"))
    pixels = base64.b64decode(shot["rgba"])
    colors = [bytes([249, 219, 166, 255]), bytes([21, 79, 89, 255])]
    assert pixels == b"".join(colors[int(bit) ^ value["reverse"]] for bit in value["grid"])
    return dict(revision=actual["revision"], source=value["source"], setting=value["setting"],
                offset=value["offset"], rgba256=sha256(pixels).hexdigest())


def providers(c, target):
    choices = c.call("candidates", **target, path="/provider", action="weave")
    return sorted(row["value"] for row in choices["items"])


def consumer(c, home, tmp):
    archive, = (home / "Packages" / SWATCH).rglob(SWATCH + ".cti")
    package, = [p for p in c.call("library")["packages"] if p["name"] == SWATCH]
    assert archive.read_bytes() == (tmp / (SWATCH + ".cti")).read_bytes()
    return dict(sha256=sha256(archive.read_bytes()).hexdigest(), digest=package["digest"])


def reject(c, operation, **kwargs):
    try:
        c.call(operation, **kwargs)
    except ToolError as e:
        return e.payload["err"]
    raise AssertionError(f"{operation} unexpectedly accepted {kwargs}")


def prepare(tmp, home, report):
    assert not home.exists()
    report["services"] = install_services(HOST, home, REL / "Plugins", services=["mcp", "gui", "encode.png"])
    with Client(HOST, home=home, mode="isolated") as c:
        for name in CONTRACT, SWATCH, CELL:
            assert c.call("install", path=str(tmp / (name + ".cti")))["name"] == name
        c.call("env.create", environment=ENV)
        s = c.call("open", environment=ENV)["space"]
        i = c.call("create", space=s, plugin=SWATCH)["id"]
        target = dict(space=s, id=i)
        report["consumer"] = consumer(c, home, tmp)
        assert providers(c, target) == ["", CELL]
        assert c.call("install", path=str(tmp / (TWILL + ".cti")))["name"] == TWILL
        assert consumer(c, home, tmp) == report["consumer"]
        assert providers(c, target) == ["", CELL, TWILL]
        report["options"] = {}
        for provider, field in [(CELL, "generation"), (TWILL, "floatLength")]:
            schema = c.call("candidates", **target, path="", action="weave", args=dict(provider=provider))
            fields = schema["schema"]["fields"]["options"]["fields"]
            assert list(fields) == [field]
            report["options"][provider] = fields
        report["rejected"] = {
            "missing": reject(c, "job.start", **target, name="weave", args={}),
            "crossed": reject(c, "job.start", **target, name="weave",
                              args=dict(provider=TWILL, options=dict(generation=5))),
            "outOfRange": reject(c, "job.start", **target, name="weave",
                                 args=dict(provider=CELL, options=dict(generation=-1))),
        }
        assert not c.call("job.list", space=s)["jobs"]
        c.call("env.flush", space=s)
        return i


def command(tmp, script):
    return [APP / "cutrans", "--studio", "--silent", "--environment", ENV,
            "--nanoui-script=" + ";".join(script),
            "--nanoui-snapshot=" + str(tmp / "final.png")]


def select(provider, field, value, prefix):
    return ["id:argument/weave/field/provider",
            "id:argument/weave/option/provider/" + provider,
            "id:argument/weave/field/options/" + field, "chord:cmd+a", f"type:{value}", "key:enter",
            f"targets:{prefix}.json", f"snap:{prefix}.png"]


def controls(prefix, title, field, value):
    rows = json.loads(prefix.with_suffix(".json").read_text())
    args = {r["id"].split("/field/")[1]:r["value"] for r in rows
            if r["id"].startswith("argument/weave/field/")}
    assert args == {"provider":title, "offset":str(OFFSET), "options/" + field:str(value)}, args
    return args


def jobs(c, s):
    return {job["job"]: job for job in c.call("job.list", space=s)["jobs"] if job["name"] == "weave"}


def wait(c, job, running=False):
    stop = time.monotonic() + 30
    while True:
        state = c.call("job.status", **job)
        if running and state["status"] == "running" and state["progress"] > 0:
            return state
        if state["status"] not in ("queued", "running"):
            assert not running and state["status"] == "ready", state
            return state
        if time.monotonic() > stop:
            raise TimeoutError(state)
        time.sleep(.01)


def desktop(tmp, home, i, report):
    before, started, switched, first, done = [Pause(tmp) for _ in range(5)]
    script = ["resize:1180x800", f"id:composition/{i}", "id:tab/inspector", before.step,
              "id:action/weave", *select(CELL, "generation", GENERATION, tmp / "cell"),
              "id:submit/weave", started.step,
              "id:action/weave", *select(CELL, "generation", 17, tmp / "draft"),
              *select(TWILL, "floatLength", FLOAT, tmp / "twill"), "id:submit/weave", switched.step,
              "id:tab/stage", "live:0.35", f"snap:{tmp}/first.png", first.step,
              "live:0.35", done.step]
    env = {**os.environ, "CUTRANS_HOME":str(home)}
    proc = subprocess.Popen(command(tmp, script), env=env, stdout=subprocess.PIPE, text=True)
    try:
        before.wait(proc)
        with Client(HOST, home=home, mode="attach") as c:
            s, = [r["space"] for r in c.call("env.list")["spaces"] if r["environment"] == ENV]
            target = dict(space=s, id=i)
            base = c.call("read", **target)
            before.resume()
            started.wait(proc)
            key, = jobs(c, s)
            cell = dict(space=s, job=key)
            begin = wait(c, cell, running=True)
            started.resume()
            switched.wait(proc)
            second, = set(jobs(c, s)) - {key}
            twill = dict(space=s, job=second)
            end = c.call("job.status", **cell)
            assert end["status"] == "running" and 0 < begin["progress"] < end["progress"] < 1
            assert begin["message"] == end["message"] == "演算交织点"
            assert begin["revision"] == end["revision"] == base["revision"]
            report["inFlight"] = dict(job=key, next=second, before=begin["progress"],
                                      after=end["progress"], message=end["message"],
                                      status=end["status"], revision=end["revision"])
            report["forms"] = [controls(tmp / "cell", "细胞繁衍", "generation", GENERATION),
                               controls(tmp / "draft", "细胞繁衍", "generation", 17),
                               controls(tmp / "twill", "人字斜纹", "floatLength", FLOAT)]
            assert consumer(c, home, tmp) == report["consumer"]
            assert not wait(c, cell)["stale"]
            assert not wait(c, twill)["stale"]
            assert c.call("read", **target) == base
            c.call("job.commit", **cell)
            report["cell"] = verify_image(c, target, expected(CELL, GENERATION))
            assert report["cell"]["revision"] == base["revision"] + 1
            assert c.call("job.status", **twill)["stale"]
            report["rejected"]["overwrite"] = reject(c, "job.commit", **twill)
            assert verify_image(c, target, expected(CELL, GENERATION)) == report["cell"]
            switched.resume()
            first.wait(proc)
            c.call("undo", space=s)
            assert c.call("read", **target)["value"] == base["value"]
            assert not c.call("job.status", **twill)["stale"]
            c.call("job.commit", **twill)
            report["twill"] = verify_image(c, target, expected(TWILL, FLOAT))
            assert report["twill"]["revision"] == base["revision"] + 3
            saved = c.call("env.flush", space=s)
            assert saved["savedRevision"] == report["twill"]["revision"]
            first.resume()
            done.wait(proc)
            done.resume()
        out, _ = proc.communicate(timeout=30)
        assert proc.returncode == 0 and not json.loads(out)["layoutIssue"], out
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=10)


def reopen(tmp, home, i, report):
    with Client(HOST, home=home, mode="isolated") as c:
        s = c.call("open", environment=ENV)["space"]
        target = dict(space=s, id=i)
        assert verify_image(c, target, expected(TWILL, FLOAT)) == report["twill"]
        report["mcp"] = []
        # Send two independent sets of options from an MCP client.  Each result
        # stays provisional until explicitly adopted.
        for provider, key, value, offset in [(TWILL, "floatLength", 2, 1), (CELL, "generation", 5, 20)]:
            saved = c.call("read", **target)
            args = dict(provider=provider, offset=offset, options={key: value})
            result = c.call("job.start", **target, name="weave", args=args, revision=saved["revision"])
            job = dict(space=s, job=result["job"])
            assert not wait(c, job)["stale"]
            assert c.call("read", **target) == saved
            c.call("job.commit", **job)
            proof = verify_image(c, target, expected(provider, value, offset))
            assert proof["revision"] == saved["revision"] + 1
            report["mcp"].append(proof)
        assert consumer(c, home, tmp) == report["consumer"]
        assert c.call("env.flush", space=s)["savedRevision"] == report["mcp"][-1]["revision"]
        c.call("env.export", space=s, path=str(tmp / "export"))
        deps = json.loads((tmp / "export/environment.json").read_text())["plugins"]
        assert set(deps) == {CONTRACT, SWATCH}, deps
        assert deps[SWATCH] == report["consumer"]["digest"]
        report["dependencies"] = deps
    with Client(HOST, home=home, mode="isolated") as c:
        for provider in (CELL, TWILL):
            c.call("uninstall", plugin=provider)
        assert not {CELL, TWILL}.intersection(p["name"] for p in c.call("library")["packages"])
    with Client(HOST, home=home, mode="isolated") as c:
        target = dict(space=c.call("open", environment=ENV)["space"], id=i)
        assert consumer(c, home, tmp) == report["consumer"]
        assert providers(c, target) == [""]
        report["rejected"]["removed"] = reject(c, "job.start", **target, name="weave",
                                                args=dict(provider=CELL, options=dict(generation=4)))
        report["withoutProviders"] = verify_image(c, target, expected(CELL, 5, 20))
        assert report["withoutProviders"] == report["mcp"][-1]
    out = subprocess.check_output(command(tmp, ["resize:1180x800", f"id:composition/{i}", "id:tab/stage",
                                                 "live:0.45", f"snap:{tmp}/reopened.png"]),
                                  env={**os.environ, "CUTRANS_HOME": str(home)}, text=True)
    assert json.loads(out)["revision"] == report["withoutProviders"]["revision"]


def main():
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as folder:
        tmp = Path(folder).resolve()
        home = tmp / "empty"
        report = {"executables": {path.name: sha256(path.read_bytes()).hexdigest()
                                  for path in (HOST, APP / "cutrans")}}
        build(tmp, report)
        i = prepare(tmp, home, report)
        desktop(tmp, home, i, report)
        shutil.copyfile(tmp / "final.png", tmp / "second.png")
        reopen(tmp, home, i, report)
        assert report["rejected"] == dict(missing="MissingProvider", crossed="UnknownField",
                                          outOfRange="BelowMinimum", overwrite="StaleJob",
                                          removed="UnavailableProvider"), report["rejected"]
        for image in ["cell", "twill", "first", "second", "reopened"]:
            shutil.copyfile(tmp / (image + ".png"), PROOF / (image + ".png"))
        (PROOF / "result.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        print("Verified", report["rejected"], PROOF)


if __name__ == "__main__":
    main()
