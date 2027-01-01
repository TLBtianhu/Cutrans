"""Exercise the public schema service, GUI and attached MCP in a private profile."""
import json
import os
from hashlib import sha256
from pathlib import Path
import subprocess
import sys
import time
import tempfile

SRC = Path(__file__).resolve().parent
SDK = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(SDK))
from client import Client, ToolError, install_services

APP = SDK.parent / "Cutrans 0.46.app" / "Contents" / "MacOS"
HOST = APP / "cutrans-headless"
GUI = APP / "cutrans"
BUILD = sys.argv[2]
assert BUILD.isdecimal()
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"]) / BUILD
ENV = "印前校对"
SHIP = ("demo.scale", "demo.dial", "folio.print", "folio.auto", "folio.form", "folio.desk", "check.fields", "check.surface")
REPORT = {"build": BUILD, "windows": {}, "schemas": {}}
SEED = {
    "reserve": 5,
    "sides": "duplex",
    "runs": [
        {"$id": "map", "name": "展区导览", "active": True, "copies": 10, "pages": 3},
        {"$id": "tour", "name": "讲解提纲", "active": True, "copies": 2, "pages": 7},
    ],
}


def setup(work):
    PROOF.mkdir(exist_ok=True)
    os.environ.update(
        CUTRANS_HOME=str(work / "profile"), CUTRANS_PROVIDERS=json.dumps({"gui":"folio.desk", "schema":"folio.form"}),
        TMPDIR=str(work), ZIG_LOCAL_CACHE_DIR=str(work / "zig-local"), ZIG_GLOBAL_CACHE_DIR=str(work / "zig-global"),
        CLANG_MODULE_CACHE_PATH=str(work / "modules"),
    )
    for p in SHIP:
        directory = SDK / "example" / p if p.startswith("demo.") else SRC / p
        deps = ["--lib", SDK / "example" / "demo.scale"] if p == "demo.dial" else []
        subprocess.run([sys.executable, "-B", SDK / "pack.py", directory, work / f"{p}.cti", *deps],
                       check=True, timeout=120, cwd=work)
    REPORT["cti"] = {
        name: json.loads((work / f"{name}.cti").read_bytes())["sha256"] for name in SHIP
    }
    return install_services(HOST, os.environ["CUTRANS_HOME"], SDK.parent / "Plugins",
                            services=["mcp", "canvas"])


def desk(work, tag, item, *, provider="folio.form", size="1080x730", dark=False, extra=(), attached=None):
    targets = work / f"{tag}.json"
    steps = [f"resize:{size}", f"id:composition/{item}", "id:tab/inspector", *extra,
             "live:0.1", f"targets:{targets}"]
    cmd = [GUI, "--studio", "--environment", ENV, "--silent",
           f"--nanoui-snapshot={PROOF / (tag + '.png')}", "--nanoui-script=" + ";".join(steps)]
    if dark:
        cmd.append("--nanoui-dark")
    log = work / f"{tag}.log"
    with log.open("w") as stderr, subprocess.Popen(
        cmd, env=dict(os.environ, CUTRANS_PROVIDERS=json.dumps({"gui":"folio.desk", "schema":provider})), stdout=subprocess.PIPE, stderr=stderr,
        text=True, cwd=work,
    ) as process:
        try:
            if attached:
                ready = work / "ready.json"
                deadline = time.monotonic() + 12
                while not ready.exists() and process.poll() is None and time.monotonic() < deadline:
                    time.sleep(.01)
                assert ready.exists(), log.read_text()[-2000:]
                with Client(HOST, mode="attach") as c:
                    s, = [e["space"] for e in c.call("env.list")["spaces"] if e["environment"] == ENV]
                    attached(c, s)
            stdout, _ = process.communicate(timeout=45)
        except BaseException:
            if process.poll() is None:
                process.kill()
            process.wait()
            print(log.read_text()[-2000:])
            raise
    assert not process.returncode, (tag, stdout[-1000:], log.read_text()[-1500:])
    state = json.loads(stdout.splitlines()[-1])
    assert state["id"] == item and state["route"] == "inspector"
    content = json.loads(targets.read_text())
    short = {x["id"]: x for x in content}
    assert short["tab/inspector"]["label"] == ("参数校对" if int(size.split("x")[0]) >= 960 else "参数")
    print(tag, state["revision"], state["message"],
          [(x["id"], x["value"]) for x in content if x["id"].startswith(
              ("field/", "option/", "surface/", "action/", "argument/"))], flush=True)
    REPORT["windows"][tag] = {
        "screenshot": tag + ".png", "schema": provider, "size": size, "dark": dark,
        "revision": state["revision"], "selection": state["selection"],
        "controls": {key: x["value"] for key, x in short.items() if key.startswith(
            ("field/", "option/", "surface/", "action/", "argument/"))},
    }
    return short, state


def measure(c, s, dial, paper):
    state = c.call("env.flush", space=s)
    assert state["revision"] == state["savedRevision"] and not state["pending"], state
    return {name: {"logic": c.call("read", space=s, id=i)["value"],
                   "result": c.call("observe", space=s, id=i)["value"]}
            for name, i in (("dial", dial), ("paper", paper))}


def exported(c, s, where):
    receipt = c.call("env.export", space=s, path=str(where), includePackages=False)
    manifest = json.loads((where / "environment.json").read_bytes())
    assert set(manifest["plugins"]) == {"demo.dial", "demo.scale", "folio.print"}, manifest
    digests = {p.stem: sha256(p.read_bytes()).hexdigest()
               for p in (where / "Compositions").glob("*.cut")}
    assert len(digests) == 2 and digests == manifest["compositions"]
    return dict(revision=receipt["revision"], plugins=manifest["plugins"], cuts=digests)


def run(work):
    installed = setup(work)
    REPORT["factoryPackages"] = installed
    assert set(installed) == {"ct.mcp", "ct.ui.canvas"}, installed
    with Client(HOST, mode="isolated") as c:
        for p in SHIP:
            c.call("install", path=str(work / f"{p}.cti"))
        for pkg in ("demo.dial", "folio.print"):
            spec = json.loads(json.loads((work / f"{pkg}.cti").read_bytes())["manifest"])
            assert "ui" not in spec
            input_data = dict(plugin=pkg, ui=None, width=800, height=690, dark=False, schema=spec["schema"],
                              actions=spec.get("actions"), editors=spec.get("editors"))
            layouts = REPORT["schemas"][pkg] = {}
            for mode in ("folio.form", "folio.auto"):
                layouts[mode] = c.call("service.call", service="schema", name=mode, input=input_data)["value"]
            assert layouts["folio.auto"] == {"layout": None, "bounded": "number", "segments": 0}
            form = layouts["folio.form"]["layout"]
            assert form["kind"] == "column"
            if pkg == "demo.dial":
                layouts["check.surface"] = c.call(
                    "service.call", service="schema", name="check.surface", input=input_data)["value"]
                assert layouts["check.surface"]["layout"] == {
                    "kind":"canvas", "editor":"demo.dial/main", "height":160}
                assert form["children"][0] == dict(layouts["check.surface"]["layout"], height=152)
            else:
                assert form["children"][1] == {"kind":"list", "path":"/runs"}
                assert form["children"][2]["children"][-1]["kind"] == "row"
                for width in (0, 699, 700):
                    size = dict(input_data, width=width)
                    layout = c.call("service.call", service="schema", name="folio.form", input=size)["value"]["layout"]
                    last = layout["children"][2]["children"][-1]
                    assert last["kind"] == ("row" if width >= 700 else "field"), last
        fallback = dict(schema={"type":"object", "fields":{
            "x":{"type":"number"}, "points":{"type":"array","items":{"type":"number"}}}},
            actions=None, editors=None, ui=None, plugin="check.nested")
        service = dict(service="schema", name="folio.form")
        assert c.call("service.call", **service, input=fallback)["value"]["layout"] is None
        override = {"kind":"field", "path":"/x"}
        explicit = dict(fallback, ui=override)
        assert c.call("service.call", **service, input=explicit)["value"]["layout"] == override
        c.call("env.create", environment=ENV)
        space = c.call("open", environment=ENV)["space"]
        dial = c.call("create", space=space, plugin="demo.dial", title="套色标记")["id"]
        paper = c.call("create", space=space, plugin="folio.print", title="导览印量", values=SEED)["id"]
        base = measure(c, space, dial, paper)
        before = exported(c, space, work / "before")
        REPORT["original"] = before
        assert base["paper"]["logic"] == SEED
        assert base["dial"]["result"]["fraction"] == .25
        assert base["paper"]["result"]["sheets"] == 33
    bare, _ = desk(work, "canvas", dial, provider="check.surface")
    combined, _ = desk(work, "dial", dial)
    plain, _ = desk(work, "dial-fields", dial, provider="check.fields")
    assert {"field/amount", "action/set"} <= plain.keys()
    def surfaces(targets):
        return [entry for key, entry in targets.items() if key.startswith("surface/")]
    assert len(surfaces(bare)) == len(surfaces(combined)) == 1
    assert {"field/amount", "action/set"} <= combined.keys()
    REPORT["height"] = "Canvas mounted at both 152 and 160 pt."
    paper_form, _ = desk(work, "paper", paper, dark=True, extra=("id:row/runs/@tour",))
    assert {"field/runs/@tour/copies", "option/sides/duplex"} <= paper_form.keys()
    def form_positions(targets):
        return [targets["field/runs/@tour/" + key]["rect"] for key in ("copies", "pages")]
    wide = form_positions(paper_form)
    assert wide[0]["y"] == wide[1]["y"] and wide[0]["x"] < wide[1]["x"], wide
    dial_auto, _ = desk(work, "dial-auto", dial, provider="folio.auto", dark=True)
    assert "field/amount" in dial_auto
    paper_auto, _ = desk(work, "paper-auto", paper, provider="folio.auto", size="800x700",
                         extra=("id:row/runs/@tour",))
    assert {"field/sides", "field/runs/@tour/copies"} <= paper_auto.keys()
    with Client(HOST, mode="isolated") as c:
        s = c.call("open", environment=ENV)["space"]
        assert measure(c, s, dial, paper) == base
        REPORT["afterLayoutChanges"] = exported(c, s, work / "unchanged")
        assert REPORT["afterLayoutChanges"] == before

    def dial_live(c, s):
        assert c.call("observe", space=s, id=dial)["value"]["fraction"] == 0.625
        original = c.call("read", space=s, id=dial, path="/amount")
        assert original["value"] == 0.625
        c.call("patch", space=s, id=dial, revision=original["revision"],
               patches=[dict(op="replace", path=original["stablePath"], value=0.875)])
        assert c.call("observe", space=s, id=dial)["value"]["fraction"] == 0.875

    ready = work / "ready.json"
    dial_edit, _ = desk(work, "dial-mcp", dial, provider="folio.auto", attached=dial_live,
                        extra=("id:field/amount", "chord:cmd+a", "type:0.625", "key:enter",
                               f"targets:{ready}", "live:2"))
    assert dial_edit["field/amount"]["value"] in ("0.875", "0.88")
    ready.unlink()

    def reorder(c, s):
        before = c.call("read", space=s, id=paper)
        assert before["value"] == SEED
        swapped = dict(SEED, runs=list(reversed(SEED["runs"])))
        c.call("write", space=s, id=paper, revision=before["revision"], values=swapped)
        assert c.call("read", space=s, id=paper, path="/runs/0/copies")["stablePath"] == "/runs/@tour/copies"

    changed, _ = desk(work, "paper-edit", paper, size="840x700", attached=reorder,
                      extra=("id:row/runs/@tour", "id:field/runs/@tour/copies",
                             "chord:cmd+a", "type:6", f"targets:{ready}", "live:2", "key:enter"))
    assert changed["field/runs/@tour/copies"]["value"] == "6"
    narrow = form_positions(changed)
    assert narrow[0]["y"] < narrow[1]["y"], narrow
    REPORT["formPositions"] = dict(wide=wide, narrow=narrow)
    ready.unlink()
    with Client(HOST, mode="isolated") as c:
        s = c.call("open", environment=ENV)["space"]
        updated = measure(c, s, dial, paper)
        REPORT["afterEdits"] = exported(c, s, work / "edited")
        assert REPORT["afterEdits"]["revision"] == before["revision"] + 4
        assert updated["dial"]["result"]["fraction"] == .875
        assert updated["paper"]["result"]["sheets"] == 49
        assert updated["paper"]["logic"]["runs"][0]["copies"] == 6
        assert updated["paper"]["logic"]["runs"][1] == SEED["runs"][0]
        current = c.call("read", space=s, id=paper, path="/runs/@tour/copies")
        try:
            c.call("patch", space=s, id=paper, revision=current["revision"],
                   patches=[dict(op="replace", path=current["stablePath"], value=10001)])
            raise AssertionError("The print limit was not enforced")
        except ToolError as error:
            assert error.payload["err"] == "AboveMaximum", error.payload
            REPORT["invalidCopies"] = error.payload["err"]
        assert c.call("env.status", space=s)["revision"] == current["revision"]
        c.call("patch", space=s, id=paper, revision=current["revision"],
               patches=[dict(op="replace", path="/sides", value="single")])
        assert c.call("observe", space=s, id=paper)["value"]["sheets"] == 77
        c.call("undo", space=s, revision=current["revision"] + 1)
        assert measure(c, s, dial, paper) == updated
        REPORT["afterMcpUndo"] = exported(c, s, work / "mcp-undo")
        assert REPORT["afterMcpUndo"] == dict(REPORT["afterEdits"], revision=current["revision"] + 2)

    def check_toggle(c, s):
        assert c.call("observe", space=s, id=paper)["value"]["sheets"] == 25
        assert c.call("read", space=s, id=paper, path="/runs/@tour/active")["value"] is False

    _, after = desk(work, "undo", paper, dark=True, attached=check_toggle,
                    extra=("id:row/runs/@tour", "id:field/runs/@tour/active",
                           f"targets:{ready}", "live:1.5", "id:studio/undo"))
    ready.unlink()
    assert after["revision"] == REPORT["afterMcpUndo"]["revision"] + 2
    rect = surfaces(combined)[0]["rect"]
    x, y = rect["x"] + rect["w"] * .375, rect["y"] + rect["h"] * .5

    def check_surface(c, s):
        result = c.call("observe", space=s, id=dial)["value"]["fraction"]
        assert abs(result - .375) < .02, result
        REPORT["canvasClick"] = {"rect": rect, "windowPoint": [x, y], "fraction": result}

    _, moved = desk(work, "canvas-undo", dial, attached=check_surface,
                    extra=(f"at:{x:.3f},{y:.3f}", f"targets:{ready}",
                           "live:1.5", "id:studio/undo"))
    assert moved["revision"] == after["revision"] + 2
    after = moved

    with Client(HOST, mode="isolated") as c:
        s = c.call("open", environment=ENV)["space"]
        assert measure(c, s, dial, paper) == updated
        final = exported(c, s, work / "after")
        assert final == dict(REPORT["afterEdits"], revision=after["revision"])
        REPORT["afterGuiUndo"] = final
        REPORT["dial"] = [.25, .625, .875]
        REPORT["paper"] = {"duplex": [33, 49], "single": 77, "tourDisabled": 25, "restored": 49}
        # Unload both entry points, reopen with just the runtime and MCP.
        c.call("close", space=s)
        for name in ("check.surface", "check.fields", "folio.desk", "folio.form", "folio.auto"):
            c.call("uninstall", plugin=name)
        assert not c.call("service.list", service="schema")["services"]
        assert not c.call("service.list", service="gui")["services"]
    with Client(HOST, mode="isolated") as c:
        s = c.call("open", environment=ENV)["space"]
        assert measure(c, s, dial, paper) == updated
        REPORT["afterRemoval"] = exported(c, s, work / "removed")
        assert REPORT["afterRemoval"] == final
    (PROOF / "result.json").write_text(json.dumps(REPORT, ensure_ascii=False, indent=2) + "\n")
    print(PROOF / "result.json", REPORT["height"], REPORT["paper"], REPORT["dial"])


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        run(Path(tmp))
