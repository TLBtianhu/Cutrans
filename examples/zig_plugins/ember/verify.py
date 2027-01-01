"""Verify a macOS delivery using only the release, the CTIs and service archive."""
import argparse
import base64
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import random
import statistics
import subprocess
import sys
import tempfile
import time

from build import APP, LIB, TARGETS, hashes
from guest import check


def digest(file):
    return sha256(file.read_bytes()).hexdigest()


def vectors(client, space, error):
    """Compare all lags against a separate Python calculation in a blank workspace."""
    key = dict(space=space, id=client.call("create", space=space, plugin=APP)["id"])
    revision = client.call("read", **key)["revision"]
    rng = random.Random(90)
    differences = []
    for n in (8, 11, 127, 256, 512):
        for lag in (-min(n // 4, 64), 0, min(n // 4, 64)):
            a = [rng.randrange(-300, 301) for _ in range(n)]
            b = [37 - 2 * a[i - lag] if 0 <= i - lag < n else rng.randrange(-20, 21)
                 for i in range(n)]
            values = dict(a=a, b=b, radius=64, swap=False, rateHz=44100)
            revision = client.call("write", **key, values=values, revision=revision)["revision"]
            result = client.call("observe", **key, revision=revision)["value"]
            radius = min(n // 2, 64)
            assert result["radius"] == radius and len(result["curve"]) == 2 * radius + 1
            assert result["lag"] == lag and result["inverted"], result
            for delta, value in enumerate(result["curve"], -radius):
                x = a[max(0, -delta):min(n, n - delta)]
                y = b[max(0, delta):min(n, n + delta)]
                mx, my = statistics.mean(x), statistics.mean(y)
                centered = sum((u - mx) * (v - my) for u, v in zip(x, y))
                expected = centered / ((len(x) - 1) * statistics.stdev(x) * statistics.stdev(y))
                differences.append(abs(value - expected))
    assert max(differences) < 1e-12
    values["a"] = [0.123] * n
    revision = client.call("write", **key, values=values, revision=revision)["revision"]
    silent = client.call("observe", **key)["value"]
    assert not silent["valid"] and "lag" not in silent and all(v is False for v in silent["curve"])
    values["b"].pop()
    try:
        client.call("write", **key, values=values, revision=revision)
    except error as exc:
        assert exc.payload["err"] == "PluginValidationFailed", exc
    else:
        raise AssertionError("Unequal channels were accepted")
    assert client.call("read", **key)["revision"] == revision
    return dict(cases=15, samples=len(differences), maxAbsError=max(differences),
                constantRejected=True, mismatchRejected=True)


def views(client, key):
    def draw(observer, grid):
        view = dict(key, observer=observer, viewId="measure")
        client.call("view.create", **view)
        client.call("view", **view, editor=APP + "/scope", settings=dict(grid=grid))
        return view

    def rgba(view):
        out = client.call("observe", **view, editor=APP + "/scope", request=dict(width=320, height=200),
                          delivery=dict(encoding="rgba"))
        pixels = base64.b64decode(out["rgba"])
        assert len(pixels) == 320 * 200 * 4
        return sha256(pixels).hexdigest()

    original = client.call("observe", **key)
    first = draw("one", True)
    second = draw("two", False)
    before = rgba(first)
    hidden = rgba(second)
    assert before != hidden and rgba(first) == before
    client.call("view", **second, editor=APP + "/scope", settings=dict(grid=True))
    assert rgba(second) == before
    after = client.call("observe", **key)
    assert original["revision"] == after["revision"] and original["value"] == after["value"]
    return dict(grid=before, noGrid=hidden, revision=after["revision"])


def verify(kit, deliver, services, proof, tmp):
    sys.path.insert(0, str(kit / "SDK"))
    from client import Client, ToolError, install_services

    app = kit / "Cutrans 0.46.app" / "Contents" / "MacOS"
    host, desktop = app / "cutrans-headless", app / "cutrans"
    packages = deliver / "aarch64-macos"
    report = dict(host=digest(host), desktop=digest(desktop), sdk=digest(kit / "Cutrans-SDK-0.46.zip"))
    expected = json.loads((deliver / "hashes.json").read_text())
    for target in TARGETS:
        assert hashes(deliver / target / f"{LIB}.cti") == expected[LIB]
        assert hashes(deliver / target / f"{APP}.cti") == expected[APP][target]
    report["packages"] = expected
    report["headless"] = check(host, packages, tmp / "headless")
    home = tmp / "gui"
    report["installed"] = install_services(host, home, services, services=["gui", "mcp"])
    with Client(host, home=home, mode="isolated") as c:
        for name in (LIB, APP):
            c.call("install", path=str(packages / f"{name}.cti"))
        c.call("env.create", environment="Ember")
        space = c.call("open", environment="Ember")["space"]
        item = c.call("create", space=space, plugin=APP)
        assert item == dict(id=1, revision=1)
        assert c.call("env.flush", space=space)["savedRevision"] == 1
        report["views"] = views(c, dict(space=space, id=1))
        report["oracle"] = vectors(c, c.call("blank")["space"], ToolError)

    def screen(name, dark, script):
        command = [desktop, "--studio", "--silent", "--environment", "Ember",
                   f"--nanoui-snapshot={proof}/{name}.png", f"--nanoui-script={script}"]
        if dark:
            command.append("--nanoui-dark")
        return subprocess.Popen(command, env=dict(os.environ, CUTRANS_HOME=str(home)), text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def finish(process, rev):
        out, err = process.communicate(timeout=25)
        assert process.returncode == 0, (out, err)
        state = json.loads(out)
        assert state["revision"] == rev and state["id"] == 1 and state["layoutIssue"] == "", state
        return {k: state[k] for k in ("revision", "id", "route", "layoutIssue", "properties")}

    def fields(name):
        data = {t["id"]: t for t in json.loads((tmp / name).read_text())}
        assert data["field/swap"]["available"] and data["image/stage"]["available"]
        return dict(swap=data["field/swap"]["selected"], rate=data["field/rateHz"]["value"])

    def observe(c, key, rev, rate):
        values = c.call("read", **key, revision=rev)["value"]
        assert values["swap"] and values["rateHz"] == rate, values
        response = c.call("observe", **key, revision=rev)
        value = response["value"]
        assert value["reference"] == "B" and value["lag"] == -2
        assert math.isclose(value["microseconds"], -2e6 / rate) and value["inverted"]
        assert abs(value["coefficient"] + 1) < 1e-12 and response["revision"] == rev
        return dict(revision=rev, rate=rate, projection=value)

    script = (f"resize:1100x700;id:composition/1;live:0.2;targets:{tmp}/initial;"
              f"id:field/swap;live:0.1;targets:{tmp}/swap;id:studio/undo;live:0.1;targets:{tmp}/undo;"
              f"id:studio/redo;live:0.2;targets:{tmp}/ready;live:3;targets:{tmp}/saved")
    with screen("overview", False, script) as process:
        deadline = time.monotonic() + 20
        while not (tmp / "ready").exists():
            assert process.poll() is None and time.monotonic() < deadline, "desktop failed before attach"
            time.sleep(0.02)
        with Client(host, home=home, mode="attach") as c:
            space = next(r["space"] for r in c.call("env.list")["spaces"] if r["environment"] == "Ember")
            key = dict(space=space, id=1)
            changes = [observe(c, key, 4, 48000)]
            c.call("patch", **key, revision=4, patches=[dict(op="replace", path="/rateHz", value=96000)])
            changes.append(observe(c, key, 5, 96000))
            c.call("undo", space=space, revision=5)
            changes.append(observe(c, key, 6, 48000))
            c.call("redo", space=space, revision=6)
            changes.append(observe(c, key, 7, 96000))
            c.call("env.flush", space=space)
            saved = c.call("env.status", space=space)
            assert saved["savedRevision"] == saved["revision"] == 7 and not saved["pending"] and not saved["error"]
            report["attachedMCP"] = changes
            report["saved"] = saved
        report["gui"] = finish(process, 7)
    actions = [fields(name) for name in ("initial", "swap", "undo", "ready", "saved")]
    assert [r["swap"] for r in actions] == [False, True, False, True, True]
    assert [r["rate"] for r in actions] == ["48000 Hz"] * 4 + ["96000 Hz"]
    report["gui"]["controls"] = actions
    with screen("reopened", True, f"resize:840x600;id:composition/1;live:0.3;targets:{tmp}/again") as p:
        report["reopenedGUI"] = finish(p, 7)
        assert fields("again") == actions[-1]
        report["reopenedGUI"]["controls"] = fields("again")
    with Client(host, home=home, mode="isolated") as c:
        space = c.call("open", environment="Ember")["space"]
        reopened = observe(c, dict(space=space, id=1), 7, 96000)
        assert reopened == changes[-1] and c.call("env.status", space=space)["id"] == saved["id"]
        report["reopenedMCP"] = reopened
    report["screenshots"] = {name: digest(proof / name) for name in ("overview.png", "reopened.png")}
    (proof / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({k: report[k] for k in ("oracle", "saved", "screenshots")}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("kit", "deliver", "services", "proof"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    args.proof.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=os.environ.get("CUTRANS_SCRATCH_DIR")) as tmp:
        os.environ["TMPDIR"] = tmp
        verify(*(p.resolve() for p in vars(args).values()), Path(tmp))
