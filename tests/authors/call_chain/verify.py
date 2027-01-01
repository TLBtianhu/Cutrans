"""Run the packaged loom in a new isolated profile on the signed desktop and MCP."""
from hashlib import sha256
from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile

from build import HERE, PACKAGES, build, expected, hashes, isolate, write_json

RELEASE = Path(sys.argv[1]).resolve()
SDK = RELEASE / "SDK"
BIN = RELEASE / "Cutrans 0.49.app" / "Contents" / "MacOS"
HOST = BIN / "cutrans-headless"
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])
ENV = "八综试织"
EDITOR = "loom.cloth/weave"
sys.path.insert(0, str(SDK))
from client import Client, ToolError, install_services
from automation import Pause
from pack import folder


def install(c, packages):
    digests = {}
    for i, name in enumerate(PACKAGES):
        target = packages / (name + ".cti" if i else name)
        cti = target if i else target / (name + ".cti")
        archive = json.loads(cti.read_bytes())
        manifest = json.loads(archive["manifest"])
        assert c.call("install", path=str(target)) == manifest
        digests[name] = archive["sha256"] if i else json.loads((target / "package.json").read_bytes())["digest"]
    installed = {r["name"]: r["digest"] for r in c.call("library")["packages"] if r["name"] in PACKAGES}
    assert installed == digests
    return installed


def sample(c, target, pick):
    row = c.call("observe", **target, stats=True)
    assert row["value"] == expected(pick), row
    assert row["stats"]["renders"] == 1 and row["stats"]["memoHits"] == 0, row
    return row["value"]


def snapshot(c):
    resources = c.call("runtime.resources", instances="all")
    fields = ["requests", "creates", "hits", "destroys", "failures", "leases", "bytes", "rejected"]
    result = {k: resources[k] for k in fields}
    entries = [r for r in resources["entries"] if r["provider"] in PACKAGES]
    result["entries"] = {row["provider"]: {k: row[k] for k in ("kind", "bytes", "digest", "mode", "status")}
                         for row in entries}
    assert len(result["entries"]) == len(entries)
    assert all(row["mode"] == "shared" and row["status"] == "idle" and not row["leases"] for row in entries)
    return result


def lifecycle(c, target):
    states = {}
    states["empty"] = snapshot(c)
    for key in ("cold", "repeat"):
        sample(c, target, 2)
        states[key] = snapshot(c)
    cold = states["cold"]
    assert set(cold["entries"]) == set(PACKAGES), states
    assert [cold["entries"][name]["kind"] for name in PACKAGES] == [
        "lift-order/1", "punch/1", "shaft-bits/1", "single-shaft/1"]
    assert [cold["entries"][name]["bytes"] for name in PACKAGES] == [8, 8, 256, 256]
    assert cold["creates"] - states["empty"]["creates"] == 4, states
    assert states["repeat"]["hits"] - cold["hits"] == 4, states
    assert states["repeat"]["creates"] == cold["creates"], states
    for level in ("warning", "critical", "default"):
        reply = c.call("runtime.trim", **({"level": level} if level != "default" else {}))
        assert reply["trimmed"] == (0 if level == "warning" else 4)
        trimmed = states[level] = snapshot(c)
        if level == "warning":
            assert trimmed["entries"] == cold["entries"], states
        else:
            assert not trimmed["entries"], states
        sample(c, target, 2)
        restored = states[level + "_again"] = snapshot(c)
        assert restored["entries"] == cold["entries"], states
        assert restored["creates"] - trimmed["creates"] == (0 if level == "warning" else 4), states
    return states


def editor(c, target):
    space, index = target["space"], target["id"]
    left = dict(space=space, observer="weaver", viewId="main")
    right = dict(space=space, observer="visitor", viewId="main")
    c.call("view", **left, id=index, editor=EDITOR, settings={"labels": False})
    c.call("view", **right, id=index, editor=EDITOR)
    assert not c.call("state", **left)["view"]["settings"]["labels"]
    assert c.call("state", **right)["view"]["settings"]["labels"]
    initial = c.call("read", **target)["revision"]
    for phase in ("cancel", "up"):
        frame = c.call("observe", **left, id=index, editor=EDITOR,
                       request={"width": 640, "height": 360}, delivery={"encoding": "none"})
        assert frame["pointer"] and not frame["preview"] and len(frame["targets"]) == 8
        stroke = dict(left, observation=frame["observation"])
        def move(action, i):
            button = next(t for t in frame["targets"] if t["key"] == f"pick/{i}")
            return c.call("pointer", **stroke, phase=action, x=button["x"] + button["w"] / 2,
                          y=button["y"] + button["h"] / 2)
        move("down", 1)
        move("drag", 5)
        assert c.call("observe", **left, id=index, preview=True)["value"] == expected(5)
        assert c.call("observe", **right, id=index)["value"] == expected(2)
        if phase == "cancel":
            c.call("pointer", **stroke, phase=phase)
            assert c.call("read", **target)["revision"] == initial
        else:
            assert move("up", 5)["revision"] == initial + 1
            assert c.call("observe", **right, id=index)["value"] == expected(5)
            c.call("undo", space=space, revision=initial + 1)
            assert c.call("observe", **right, id=index)["value"] == expected(2)
    return {"initial": initial, "cancel": initial, "up": initial + 1, "undo": c.call("read", **target)["revision"]}


def flush(c, space):
    saved = c.call("env.flush", space=space)
    status = c.call("env.status", space=space)
    assert not status["pending"] and not status["error"] and status["revision"] == saved["savedRevision"]
    return status["revision"]


def exercise(tmp, packages, info):
    home = tmp / "user"
    info["services"] = install_services(HOST, home, RELEASE / "Plugins", services=["gui", "mcp"])
    with Client(HOST, home=home, mode="isolated") as c:
        info["installed"] = install(c, packages)
        c.call("env.create", environment=ENV)
        space = c.call("open", environment=ENV)["space"]
        index = c.call("create", space=space, plugin="loom.cloth")["id"]
        target = dict(space=space, id=index)
        info["lifecycle"] = lifecycle(c, target)
        info["editor"] = editor(c, target)
        info["rows"] = []
        for pick in range(8):
            revision = c.call("read", **target)["revision"]
            c.call("write", **target, values={"pick": pick}, revision=revision)
            info["rows"].append(sample(c, target, pick))
        c.call("write", **target, values={"pick": 2}, revision=c.call("read", **target)["revision"])
        info["initialSaved"] = flush(c, space)
        c.call("close", space=space)
    print("Installed and checked all eight picks, observer isolation, trim and rebuild.", flush=True)
    return index


def desktop(tmp, index, dark, start, finish):
    home = tmp / "user"
    path = tmp / "rects.json"
    mode = "dark" if dark else "light"
    args = [BIN / "cutrans", "--studio", "--environment", ENV, "--silent"]
    if dark:
        args.append("--nanoui-dark")
    prefix = [f"resize:{'820x580' if dark else '1120x740'}", f"id:composition/{index}", "id:tab/stage", "live:0.4"]
    probe = ";".join([*prefix, f"targets:{path}"])
    subprocess.run([*args, "--nanoui-script=" + probe, f"--nanoui-snapshot={tmp / 'probe.png'}"],
                   check=True, timeout=40, stdout=subprocess.DEVNULL)
    def stage():
        rows = json.loads(path.read_bytes())
        image = next((t for t in rows if t["id"] == "image/stage"), None)
        assert image, [r["id"] for r in rows]
        assert image["action"] == "editSurface", image
        return image

    image = stage()
    p, scale = image["pixels"], image["deviceScale"]
    x = p["x"] + p["w"] * (finish + 0.5) / 8
    y = p["y"] + p["h"] * 0.87
    def inside(r):
        return r["x"] <= x < r["x"] + r["w"] and r["y"] <= y < r["y"] + r["h"]
    assert inside(image["visiblePixels"]) and not any(inside(r) for r in image["occludedPixels"])
    before, after = Pause(tmp), Pause(tmp)
    script = ";".join([*prefix, f"targets:{path}", before.step,
                       f"at:{x / scale:.3f},{y / scale:.3f}", "live:0.35", after.step])
    capture = PROOF / (mode + ".png")
    proc = subprocess.Popen([*args, "--nanoui-script=" + script, f"--nanoui-snapshot={capture}"],
                            stdout=subprocess.PIPE, text=True)
    try:
        before.wait(proc)
        assert image == stage()
        with Client(HOST, home=home, mode="attach") as c:
            space = next(row["space"] for row in c.call("env.list")["spaces"] if row["environment"] == ENV)
            t = dict(space=space, id=index)
            original = sample(c, t, start)
            rev = c.call("read", **t)["revision"]
            before.resume()
            after.wait(proc)
            current = sample(c, t, finish)
            assert flush(c, space) == rev + 1
            after.resume()
        stdout, _ = proc.communicate(timeout=20)
        assert proc.returncode == 0, stdout
        desktop_report = json.loads(stdout)
        assert desktop_report["id"] == index and desktop_report["revision"] == rev + 1
        assert not desktop_report["layoutIssue"] and not desktop_report["properties"]["overflowX"]
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    return dict(before=original, after=current, revision=rev + 1, screenshot=capture.name,
                sha256=sha256(capture.read_bytes()).hexdigest(), pixels=p, deviceScale=scale, point=[x / scale, y / scale])


def reopen(tmp, index, info):
    home = tmp / "user"
    with Client(HOST, home=home, mode="isolated") as c:
        space = c.call("open", environment=ENV)["space"]
        target = dict(space=space, id=index)
        assert c.call("read", **target)["revision"] == info["dark"]["revision"]
        assert not snapshot(c)["entries"]
        info["reopened"] = sample(c, target, 1)
        assert snapshot(c)["entries"] == info["lifecycle"]["cold"]["entries"]
    zero = Client(HOST, home=home, mode="isolated")
    zero.env["CUTRANS_INSTANCE_BYTES"] = "0"
    with zero as c:
        space = c.call("open", environment=ENV)["space"]
        info["zeroOutput"] = sample(c, dict(space=space, id=index), 1)
        zero_state = info["zero"] = snapshot(c)
        assert not zero_state["entries"] and zero_state["rejected"] == 4
        assert zero_state["creates"] == zero_state["hits"] == zero_state["failures"] == 0


def varied_attachment(c, tmp, packages, version, content):
    data = tmp / f"data-{version}"
    data.mkdir()
    (data / "order.txt").write_bytes(content)
    output = tmp / f"bundle-{version}"
    cti = (packages / "loom.lifts" / "loom.lifts.cti").read_bytes()
    digest = folder(cti, data, output, release=version)
    assert (output / "loom.lifts.cti").read_bytes() == cti
    assert c.call("install", path=str(output))["name"] == "loom.lifts"
    space = c.call("blank")["space"]
    index = c.call("create", space=space, plugin="loom.cloth", values={"pick": 1})["id"]
    return digest, dict(space=space, id=index)


def attachments(tmp, packages, index, info):
    with Client(HOST, home=tmp / "user", mode="isolated") as c:
        original = dict(space=c.call("open", environment=ENV)["space"], id=index)
        sample(c, original, 1)
        original_state = snapshot(c)
        digest, changed = varied_attachment(c, tmp, packages, 2, b"76543210\n")
        assert digest != info["installed"]["loom.lifts"]
        result = c.call("observe", **changed, stats=True)["value"]
        assert result == dict(pick=1, lift=6, mask=64), result
        sample(c, original, 1)
        state = c.call("runtime.resources", instances="all")
        assert state["creates"] == original_state["creates"] + 4
        assert state["hits"] == original_state["hits"] + 4
        versions = {name: sorted(r["digest"] for r in state["entries"] if r["provider"] == name)
                    for name in PACKAGES}
        for name, pair in versions.items():
            assert len(set(pair)) == len(pair) == 2 and original_state["entries"][name]["digest"] in pair
        assert digest in versions["loom.lifts"]
        c.call("close", space=changed["space"])
        c.call("uninstall", plugin="loom.lifts", digest=digest)
        retired = snapshot(c)
        assert retired["entries"] == original_state["entries"] and retired["destroys"] == 4, retired
        info["attachmentOnly"] = dict(changedDigest=digest, updated=result, versions=versions,
                                      restored=sample(c, original, 1), destroyed=retired["destroys"])
        bad_digest, broken = varied_attachment(c, tmp, packages, 3, b"02461355\n")
        try:
            c.call("observe", **broken, stats=True)
        except ToolError as failure:
            diagnostic = str(failure)
            assert failure.payload["err"] == "PluginFailed", diagnostic
        else:
            raise AssertionError("Repeated shaft was accepted")
        failed = snapshot(c)
        assert failed["failures"] == 1 and failed["rejected"] == 0 and failed["leases"] == 0, failed
        assert failed["entries"] == original_state["entries"]
        info["constructionFailure"] = dict(digest=bad_digest, error=diagnostic, resources=failed)
        c.call("close", space=broken["space"])
        c.call("uninstall", plugin="loom.lifts", digest=bad_digest)
        sample(c, original, 1)


def run(tmp):
    packages = build(SDK, tmp, PROOF)
    if len(sys.argv) > 2:
        assert hashes(packages) == hashes(Path(sys.argv[2]).resolve()), "Transfer does not match this build"
    results = {"transferSha256": hashes(packages), "sources": hashes(HERE),
               "sdk": (SDK / "docs/Contract.md").read_text(encoding="utf-8").splitlines()[0],
               "firstBuildNotes": ["The first build rejected the double pointer. Wrapped the path in a struct.",
                          "A linked Call resolved file(null, path) against its bound library despite Spec.md.",
                          "The narrow sidebar ellipsizes lift in the result summary. The edit surface shows it."]}
    index = exercise(tmp, packages, results)
    results["light"] = desktop(tmp, index, False, 2, 6)
    results["dark"] = desktop(tmp, index, True, 6, 1)
    reopen(tmp, index, results)
    attachments(tmp, packages, index, results)
    write_json(PROOF / "result.json", results)
    print(PROOF / "result.json")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as path:
        root = Path(path)
        isolate(root)
        run(root)
