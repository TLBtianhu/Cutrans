"""Run inside dev_task.py. Does not consult project sources, build caches or user profiles."""
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

source = Path(__file__).resolve().parent
dist = Path(os.getenv("CUTRANS_RELEASE", "out/releases/Cutrans 0.46 · 构建 109")).resolve()
sdk = dist / "SDK"
exe = dist / "Cutrans 0.46.app/Contents/MacOS"
host, desktop = exe / "cutrans-headless", exe / "cutrans"
sys.path.insert(0, str(sdk))
from client import Client, install_services

proof = Path(os.environ["CUTRANS_PROOF_DIR"]).resolve()
scratch = Path(os.environ["CUTRANS_SCRATCH_DIR"]).resolve()
providers = {"gui": "ridge.desk", "schema": "ridge.controls", "canvas": "ridge.frame"}
factory = {"gui": "ct.gui", "schema": "ct.ui.schema", "canvas": "ct.ui.canvas"}
environment = "山房校样"
wide, narrow = "1180x740", "620x710"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def selected(client):
    rows = client.call("service.list")["providers"]
    return {r["service"]: r["name"] for r in rows if r["selected"] and r["service"] in providers}


def library(client):
    contents = client.call("library")
    check(not contents["broken"], contents["broken"])
    return sorted(row["name"] for row in contents["packages"])


def pack(work):
    packages = {}
    for subdir in ("canvas", "schema", "gui", "postcard", "probe"):
        folder = source / subdir
        name = json.loads((folder / "plugin.json").read_text())["name"]
        out = work / (name + ".cti")
        subprocess.run([sys.executable, "-B", sdk / "pack.py", folder, out],
                       cwd=work, check=True, timeout=180)
        packages[name] = out
    return packages


def basic(home, requests):
    result = subprocess.run([host, "run", "--isolated"], text=True, capture_output=True,
                            input="".join(json.dumps({"op": op, "args": args})+"\n" for op, args in requests),
                            env=dict(os.environ, CUTRANS_HOME=str(home)), check=True, timeout=60)
    lines = result.stdout.splitlines()
    check(len(lines) == len(requests), (result.stderr, result.stdout))
    return [json.loads(line) for line in lines]


def snapshot(client, item, directory):
    saved = client.call("env.flush", space=item["space"])
    check(saved["savedRevision"] == saved["revision"] and not saved["pending"] and not saved["error"], saved)
    value = client.call("read", **item)
    frame = client.call("observe", **item, request={"width": 360, "height": 240},
                        delivery={"encoding": "rgba"})
    pixels = base64.b64decode(frame["rgba"], validate=True)
    check(len(pixels) == 360 * 240 * 4, len(pixels))
    client.call("env.export", space=item["space"], path=str(directory))
    meta = json.loads((directory / "environment.json").read_text())
    check(set(meta["plugins"]) == {"ridge.postcard"}, meta)
    return dict(values=value["value"], revision=value["revision"],
                cut=digest(directory / "Compositions" / f'{item["id"]}.cut'),
                plugins=meta["plugins"], rgba360x240=hashlib.sha256(pixels).hexdigest())


def panel_rect(targets):
    image = targets["image/paper"]
    mat = targets["bounds/image/paper"]
    scale = image["deviceScale"]
    box, inner = mat["pixels"], image["pixels"]
    w, h = box["w"], box["h"]
    width = min(w, h*1.5) * .94
    height = width / 1.5
    expected = dict(x=box["x"]+(w-width)/2, y=box["y"]+(h-height)*.44, w=width, h=height)
    error = max(abs(expected[k] - inner[k]) for k in expected)
    # The origin and lengths were snapped individually, including the outer
    # bounds which are all that can be reconstructed from targets.
    check(error <= 2, (expected, inner, box))
    return dict(deviceScale=scale, pixels=inner, outer=box, maxErrorPx=round(error, 3))


def positions(controls):
    result = {}
    for name in ("field/altitude", "field/east", "image/paper"):
        row = controls[name]
        rect = row["visiblePixels"]
        check(rect["w"] > 0 and rect["h"] > 0, row)
        result[name] = rect
    return result


class Studio:
    def __init__(self, home, work, captures):
        self.home, self.work, self.captures = home, work, captures

    def run(self, tag, size, steps=(), *, dark=False, pin=None, attached=None, bad=False):
        marker = self.work / f"{tag}.ready"
        targets = self.work / f"{tag}.json"
        png = self.work / f"{tag}.png"
        script = [f"resize:{size}", "wait:0.25", *steps, "live:0.3"]
        if attached:
            script.extend([f"targets:{marker}", "live:3.0"])
        script.append(f"targets:{targets}")
        args = [desktop, "--studio", "--environment", environment, "--silent",
                "--nanoui-snapshot=" + str(png), "--nanoui-script=" + ";".join(script)]
        if dark:
            args.append("--nanoui-dark")
        env = dict(os.environ, CUTRANS_HOME=str(self.home), CUTRANS_PROVIDERS=json.dumps(pin or {}))
        print(f"桌面 {tag}  {size}", flush=True)
        with subprocess.Popen(args, env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as app:
            try:
                if attached:
                    deadline = time.monotonic() + 30
                    while not marker.exists() and app.poll() is None and time.monotonic() < deadline:
                        time.sleep(.025)
                    check(marker.is_file(), "等待桌面挂接时未看到 targets 文件")
                    with Client(host, home=self.home, mode="attach") as client:
                        attached(client)
                out, err = app.communicate(timeout=40)
            finally:
                if app.poll() is None:
                    app.terminate()
                    app.wait(timeout=10)
        check(app.returncode == 0, (app.returncode, out[-2000:], err[-2000:]))
        report = json.loads(out.strip().splitlines()[-1])
        issue = report["layoutIssue"]
        check(bool(issue) == bad, (tag, issue, out[-1200:], err[-1200:]))
        check(png.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n", png)
        rows = json.loads(targets.read_text())
        controls = {r["id"]: r for r in rows}
        widths = [action.split(":")[1] for action in script if action.startswith("resize:")]
        rec = dict(route=report["route"], id=report["id"], revision=report["revision"],
                   layoutIssue=issue, window=widths[-1], sizes=widths, dark=dark, sha256=digest(png))
        if "image/paper" in controls:
            rec["canvas"] = panel_rect(controls)
        self.captures[tag] = rec
        print(tag, rec, list(controls)[:35], flush=True)
        return controls


def exercise(work):
    report = dict(scenarios=[4], desktop=digest(desktop), host=digest(host),
                  sdk=digest(dist / "Cutrans-SDK-0.46.zip"), captures={})
    packages = pack(work)
    report["packed"] = {k: digest(v) for k, v in packages.items()}
    home = work / "switch"
    studio = Studio(home, work, report["captures"])
    # Start without any package, install only packaged defaults and MCP.
    check(basic(home, [("service.list", {})])[0]["providers"] == [], "配置目录不是空的")
    report["installed"] = install_services(host, home, dist / "Plugins", services=["gui", "mcp"])
    with Client(host, home=home, mode="isolated") as client:
        report["original"] = selected(client)
        check(report["original"] == factory, report["original"])
        client.call("install", path=str(packages["ridge.postcard"]))
        client.call("env.create", environment=environment)
        space = client.call("open", environment=environment)["space"]
        cid = client.call("create", space=space, plugin="ridge.postcard", title="远山")["id"]
        report["before"] = snapshot(client, dict(space=space, id=cid), work / "before")
        for name in ("ridge.frame", "ridge.controls", "ridge.desk"):
            client.call("install", path=str(packages[name]))
    os.environ["CUTRANS_PROVIDERS"] = json.dumps(providers)
    with Client(host, home=home, mode="isolated") as client:
        report["chosen"] = selected(client)
        check(report["chosen"] == providers, report["chosen"])
        report["uninstall"] = {}
        for key in ("canvas", "schema", "gui"):
            package = factory[key]
            reply = client.call("uninstall", plugin=package)
            check(package not in library(client) and selected(client) == providers, reply)
            gui = client.call("service.list", service="gui")["providers"]
            if key != "gui":
                check(any(p["name"] == factory["gui"] and p["available"] for p in gui), gui)
            report["uninstall"][package] = dict(receipt=reply, gui=gui)
        report["remaining"] = library(client)
        check(set(report["remaining"]) == {*providers.values(), "ct.mcp", "ridge.postcard"}, report["remaining"])
    del os.environ["CUTRANS_PROVIDERS"]
    with Client(host, home=home, mode="isolated") as client:
        report["automatic"] = selected(client)
        check(report["automatic"] == providers, report["automatic"])
        item = dict(space=client.call("open", environment=environment)["space"], id=cid)
        report["after"] = snapshot(client, item, work / "after")
        check(report["before"] == report["after"], report)
    base = report["after"]["revision"]
    choose = ["id:shelf", f"id:composition/{cid}", "id:print", "wait:0.25"]
    controls = studio.run("wide", wide, choose)
    check(controls["field/altitude"]["available"] and "image/paper" in controls, list(controls))
    horizontal = positions(controls)
    report["widePositions"] = horizontal
    check(horizontal["image/paper"]["x"] < horizontal["field/east"]["x"], horizontal)
    check(horizontal["field/altitude"]["y"] > horizontal["field/east"]["y"], horizontal)
    check(report["captures"]["wide"]["revision"] == base, "重排或选择产生了修订")

    def change(client):
        check(selected(client) == providers, selected(client))
        spaces = client.call("env.list")["spaces"]
        space = next(s["space"] for s in spaces if s["environment"] == environment)
        target = dict(space=space, id=cid)
        report["guiEdit"] = snapshot(client, target, work / "gui")
        check(report["guiEdit"]["values"]["altitude"] == 74, report["guiEdit"])
        check(report["guiEdit"]["revision"] == base + 1, report["guiEdit"])
        old = client.call("read", **target, path="/east")
        client.call("patch", **target, revision=old["revision"],
                    patches=[dict(op="replace", path=old["stablePath"], value=35)])
        report["mcpEdit"] = snapshot(client, target, work / "mcp")
        check(report["mcpEdit"]["values"]["east"] == 35, report["mcpEdit"])
        check(report["mcpEdit"]["revision"] == base + 2, report["mcpEdit"])

    edit = ["id:field/altitude", "chord:cmd+a", "type:74", "key:enter", "wait:0.25"]
    controls = studio.run("narrow", narrow, choose + edit, dark=True, attached=change)
    check(controls["field/altitude"]["available"], controls["field/altitude"])
    vertical = positions(controls)
    report["narrowPositions"] = vertical
    check(vertical["image/paper"]["y"] < vertical["field/east"]["y"], vertical)
    check(vertical["field/altitude"]["x"] > vertical["field/east"]["x"], vertical)
    for former, latter in (("before", "guiEdit"), ("guiEdit", "mcpEdit")):
        check(report[former]["rgba360x240"] != report[latter]["rgba360x240"], (former, latter))
    studio.run("reopened", wide, choose + ["id:source", "id:proof", "id:print"])
    check(report["captures"]["reopened"]["revision"] == base + 2, report["captures"])
    with Client(host, home=home, mode="isolated") as client:
        item = dict(space=client.call("open", environment=environment)["space"], id=cid)
        report["reopened"] = snapshot(client, item, work / "reload")
        check(report["reopened"] == report["mcpEdit"], report["reopened"])
        client.call("install", path=str(packages["ridge.probe"]))
    pin = {"schema": "ridge.probe"}
    failed = studio.run("bad", wide, choose, bad=True, pin=pin)
    check("field/altitude" not in failed, list(failed))
    issue = report["captures"]["bad"]["layoutIssue"]
    check(all(s in str(issue) for s in ("ridge.probe", "ridge.postcard", "UnknownUiField",
                                        "ui.children[0].path", "/altiude")), issue)
    prior = work / "before-resize.png"
    previous = work / "before-resize.json"
    controls = studio.run("recovered", wide, choose + [
        "live:0.3", f"snap:{prior}", f"targets:{previous}", f"resize:{narrow}", "live:0.25"], pin=pin)
    ids = [row["id"] for row in json.loads(previous.read_text())]
    check("field/altitude" not in ids and "image/paper" in ids, ids)
    report["beforeResize"] = dict(sha256=digest(prior), targets=ids)
    check(controls["field/altitude"]["available"], controls["field/altitude"])
    check(report["captures"]["recovered"]["revision"] == report["reopened"]["revision"], controls)
    with Client(host, home=home, mode="isolated") as client:
        client.call("uninstall", plugin="ridge.probe")
        item = dict(space=client.call("open", environment=environment)["space"], id=cid)
        check(snapshot(client, item, work / "clean") == report["reopened"], "诊断改动了作品")

    # From another empty directory, even the first desktop launch needs no
    # original interface, MCP or PNG service. Create the print in the GUI.
    fresh = work / "independent"
    names = ["ridge.frame", "ridge.controls", "ridge.desk", "ridge.postcard"]
    receipts = basic(fresh, [("install", {"path": str(packages[n])}) for n in names] +
                     [("env.create", {"environment": environment}), ("library", {})])
    check([row["name"] for row in receipts[:4]] == names, receipts)
    report["standalone"] = sorted(p["name"] for p in receipts[-1]["packages"])
    check(report["standalone"] == sorted(names), report["standalone"])
    bare = Studio(fresh, work, report["captures"])
    controls = bare.run("independent", wide, ["id:composition/new", "id:plugin/ridge.postcard", "id:print",
                        "live:0.3", *edit, "id:option/time/dusk", "id:backstep", "id:forwardstep"], dark=True)
    check("image/paper" in controls and controls["field/altitude"]["available"], list(controls))
    copy = work / "standalone"
    receipt = basic(fresh, [("open", {"environment": environment}),
                            ("env.export", {"environment": environment, "path": str(copy)})])
    check(receipt[0].get("space") and receipt[1].get("revision") == 5, receipt)
    uid = report["captures"]["independent"]["id"]
    postcard = json.loads((copy / "Compositions" / f"{uid}.cut").read_text())
    check(postcard["values"]["altitude"] == 74 and postcard["values"]["time"] == "dusk", postcard)
    report["independentReopen"] = dict(revision=receipt[1]["revision"], postcard=postcard)
    report["ok"] = True
    shutil.copyfile(prior, proof / prior.name)
    for tag in report["captures"]:
        shutil.copyfile(work / f"{tag}.png", proof / f"{tag}.png")
    (proof / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2)+"\n")
    print("完成", proof / "report.json")


if __name__ == "__main__":
    for key in ("CUTRANS_PROVIDERS", "CUTRANS_RUNTIME"):
        os.environ.pop(key, None)
    with TemporaryDirectory(dir=scratch) as tmp:
        os.environ.update(TMPDIR=tmp, ZIG_LOCAL_CACHE_DIR=tmp+"/local", ZIG_GLOBAL_CACHE_DIR=tmp+"/global",
                          CUTRANS_HOME=tmp+"/home")
        exercise(Path(tmp))
