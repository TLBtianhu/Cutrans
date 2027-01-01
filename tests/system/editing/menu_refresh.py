"""Recheck a filtered inspector menu while a second connection edits the work.

Run with the same --host, --desktop, --sdk and --runtime options as cut_slow.py.
The recorded interval includes two process handovers, a committed MCP edit
and a desktop refresh. A sync probe checks every 5 ms. Do not interpret it
as the cost of the lookup alone.
"""
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from editing.cut_slow import options, save, sha
from service_fixture import prepare_services


def build(sdk, root):
    source = root / "lab.palette"
    source.mkdir()
    fields = dict(input=dict(type="ref", format="lab.palette"),
                  pick=dict(type="member", source="input", collection="colors"),
                  local=dict(type="local", target="/rows"),
                  memo=dict(type="string"),
                  rows=dict(type="array", identity=True, label="name", items=dict(type="object", fields={
                      "name": dict(type="string"), "intensity": dict(type="integer")})))
    spec = dict(abi=json.loads((sdk / "example/demo.dial/plugin.json").read_bytes())["abi"],
                name=source.name, title="调色卡", projection="lab.palette",
                schema=dict(type="object", fields=fields),
                formats={"lab.palette": dict(present="value", collections={"colors": dict(title="色卡")})},
                publish={"colors": dict(path="/rows")},
                ui=dict(kind="column", children=[dict(kind="field", path="/" + name)
                                                for name in ("pick", "local", "input", "memo")]))
    save(source / "plugin.json", spec)
    (source / "plugin.zig").write_text('''
const ct = @import("cutrans");
export fn ct_render(raw: *ct.CT, _: ct.Value) ct.Value {
    const c = ct.Call{.raw=raw};
    return c.object();
}
''')
    archive = root / "lab.palette.cti"
    subprocess.run([sys.executable, "-B", sdk / "pack.py", source, archive],
                   cwd=root, check=True, stdout=subprocess.DEVNULL)
    return archive, spec["abi"]


def exercise(args, root, proof, count=10000, rounds=8):
    sys.path.insert(0, str(args.sdk))
    from client import Client
    from automation import Pause
    home = root / "user"
    env = dict(os.environ, CUTRANS_HOME=str(home), CUTRANS_RUNTIME=str(args.runtime),
               HOME=str(root), CFFIXED_USER_HOME=str(root), TMPDIR=str(root) + "/")
    prepare_services(args.host, home, env=env, services=["mcp", "gui"])
    package, abi = build(args.sdk, root)

    def client(mode):
        handle = Client(args.host, home=home, mode=mode)
        handle.env.update(env)
        return handle

    values = [{"$id": f"row{i}", "name": f"颜料 {i // 2}", "intensity": i} for i in range(count)]
    key = values[-1]["$id"]
    assert count % 2 == 0
    report = dict(desktop=sha(args.desktop), host=sha(args.host), rows=count, rounds=rounds)
    with client("isolated") as c:
        c.call("install", path=str(package))
        for field in ["pick", "local"]:
            c.call("env.create", environment=field)
            space = c.call("open", environment=field)["space"]
            source = c.call("create", space=space, plugin="lab.palette", values={"rows": values})["id"]
            target = c.call("create", space=space, plugin="lab.palette", values={"input":source})["id"]
            unrelated = c.call("create", space=space, plugin="lab.palette")["id"]
            assert (source, target, unrelated) == (1, 2, 3)
            c.call("env.flush", space=space)

    for field, target in [("pick", 2), ("local", 1)]:
        gates = [Pause(root, timeout=60) for _ in range(rounds + 3)]
        script = ["resize:880x620", "live:0.25", "id:tab/inspector", f"id:field/{field}",
                  f"id:filter/{field}", "type:" + key, "live:0.1", f"targets:{root}/before.json"]
        for i, pause in enumerate(gates):
            script += [pause.step, "live:0.04", f"targets:{root}/{i}.json"]
        script += ["live:0.1", f"targets:{root}/after.json"]
        command = [args.desktop, "--studio", "--silent", "--environment", field, "--id", str(target),
                   "--nanoui-dark" if target == 2 else "--nanoui-light",
                   f"--nanoui-snapshot={proof}/choices-{field}.png", "--nanoui-script=" + ";".join(script)]

        def label(name):
            path = root / f"{name}.json"
            menu = json.loads(path.read_bytes())
            options = [(row["id"], row["label"]) for row in menu if row["id"].startswith("option/")]
            assert len(options) == 1 and options[0][0].endswith("/" + key), options
            return options[0][1]

        process = subprocess.Popen(command, env=env, cwd=root, stdout=subprocess.PIPE, text=True)
        timings = []
        try:
            gates[0].wait(process)
            before = label("before")
            assert before == f"颜料 {(count - 1) // 2} · @{key}", before
            with client("attach") as c:
                space, = (x["space"] for x in c.call("env.list")["spaces"] if x["environment"] == field)
                rev = c.call("state", space=space)["revision"]

                def patch(item, path, value):
                    nonlocal rev
                    rev = c.call("patch", space=space, id=item, revision=rev,
                                 patches=[dict(op="replace", path=path, value=value)])["revision"]

                for i in range(rounds):
                    start = time.perf_counter_ns()
                    patch(3, "/memo", str(i))
                    gates[i].resume()
                    gates[i+1].wait(process)
                    timings.append((time.perf_counter_ns() - start) / 1e6)
                    assert label(i) == before
                patch(1, "/memo", "new title for a different field")
                gates[rounds].resume()
                gates[rounds+1].wait(process)
                assert label(rounds) == before
                patch(1, f"/rows/@{key}/intensity", -1)
                gates[rounds+1].resume()
                gates[rounds+2].wait(process)
                assert label(rounds+1) == before
                patch(1, f"/rows/@{key}/name", "黛蓝")
                latest = c.call("candidates", space=space, id=target, revision=rev, path="/" + field)
                assert len(latest["items"]) == count + 1
                assert latest["items"][-1] == {"label": "黛蓝", "value": key}
            gates[-1].resume()
            stdout, _ = process.communicate(timeout=60)
            assert process.returncode == 0
        except BaseException:
            process.kill()
            process.communicate()
            raise
        state = json.loads(stdout)
        assert label("after") == "黛蓝" and state["revision"] == rev
        report[field] = dict(title=before, updated=label("after"), revisions=rev,
                             menuReads=state.get("menuReads"), menuReused=state.get("menuReused"),
                             elapsedMs=timings, medianMs=statistics.median(timings))
        save(proof / "menu-refresh.json", report)
        if abi >= 49:  # The signed 0.48 comparison build doesn't report inspection counts.
            assert state["menuReads"] == 2 and state["menuReused"] == rounds + 2, report[field]
    return report


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        result = exercise(options(), Path(tmp), Path(os.environ["CUTRANS_PROOF_DIR"]))
        print(json.dumps(result, ensure_ascii=False))
