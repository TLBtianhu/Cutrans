"""Verify the desktop's graph, rehearsal, selected members and one-step insertion through MCP."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import disk
from service_fixture import prepare_services
from editing.cut_slow import options, save, sha
from editing.transactions import packages, row, OFFSET, FORWARD, PLUGIN


def install(c, sdk, work):
    for package in packages(sdk, work):
        c.call("install", path=str(package))
    # A second provider has the same display title and can be created with
    # only its input. Its default +7 changes every downstream sample.
    folder = work / "lab.raise"
    folder.mkdir()
    spec = json.loads((work / FORWARD / "plugin.json").read_bytes())
    spec["name"] = folder.name
    fields = spec["schema"]["fields"]
    del fields["pick"]
    fields["amount"]["default"] = 7
    save(folder / "plugin.json", spec)
    (folder / "plugin.c").write_text(OFFSET)
    out = work / "raise.cti"
    subprocess.run([sys.executable, "-B", sdk / "pack.py", folder, out, "--lib", work / PLUGIN],
                   cwd=work, check=True, stdout=subprocess.DEVNULL)
    c.call("install", path=str(out))


def run(args, work, proof):
    sys.path.insert(0, str(args.sdk))
    from client import Client
    from automation import Pause
    home = work / "user"
    folder = home / "Environments" / "插入校准"
    env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/",
               CUTRANS_RUNTIME=str(args.runtime), CUTRANS_HOME=str(home))
    prepare_services(args.host, home, env=env)
    result = dict(desktop=sha(args.desktop), host=sha(args.host), cases={})

    def client(mode="isolated"):
        c = Client(args.host, mode=mode, home=home)
        c.env.update(env)
        return c

    def space(c):
        return c.call("open", environment=folder.name)["space"]

    def sample(c):
        return c.call("observe", space=space(c), id=3)["value"]["sum"]

    with client() as c:
        install(c, args.sdk, work)
        c.call("env.create", environment=folder.name)
        s = space(c)
        assert c.call("create", space=s, plugin=PLUGIN, title="测点",
                      values=dict(amount=5, rows=[row("a"), row("b")]))["id"] == 1
        assert c.call("create", space=s, plugin=FORWARD, title="传递测点",
                      values=dict(amount=1, input=1, pick="a"))["id"] == 2
        assert c.call("create", space=s, plugin=PLUGIN, title="两组读数",
                      values=dict(rows=[row("L", 2, "a"), row("R", 2, "b")]))["id"] == 3
        rev = c.call("env.flush", space=s)["revision"]
        assert sample(c) == 12
    initial = disk.read(folder)
    original = disk.stamp(folder)

    def controls(tag):
        items = json.loads((work / (tag + ".json")).read_bytes())
        mapped = {i["id"]: i for i in items}
        assert len(items) == len(mapped), items
        return mapped

    def launch(tag, ident, theme, steps, update=False):
        gate = Pause(work)
        script = ["resize:840x600", "live:0.35", "id:usage/open", *steps,
                  *([gate.step] if update else []), "live:0.3", f"targets:{work}/{tag}.json"]
        cmd = [args.desktop, "--studio", "--silent", "--environment", folder.name, "--id", str(ident),
               "--nanoui-" + theme, f"--nanoui-snapshot={proof}/insert-{tag}.png",
               "--nanoui-script=" + ";".join(script)]
        with subprocess.Popen(cmd, stdout=subprocess.PIPE, env=env, cwd=work) as proc:
            try:
                if update:
                    gate.wait(proc)
                    try:
                        assert "usage/difference" in controls("pending")
                        with client("attach") as c:
                            c.call("rename", space=space(c), id=1, title="已更名", revision=rev)
                    finally:
                        gate.resume()
                raw = proc.communicate(timeout=30)[0]
                assert proc.returncode == 0, (tag, proc.returncode)
            finally:
                if proc.poll() is None:
                    proc.kill()
        state = json.loads(raw)
        assert not state["layoutIssue"] and bool(state["message"]) == update, state
        result["cases"][tag] = {k: state[k] for k in ("id", "revision", "message")}
        return state, controls(tag)

    state, graph = launch("uses", 1, "light", ["id:usage/impact/1"])
    assert state["revision"] == rev and state["sharedSources"] == 0
    assert "直接引用" in graph["usage/downstream/2/input"]["label"]
    for k in ("L", "R"):
        assert "间接引用" in graph[f"usage/downstream/3/rows/@{k}/input"]["label"]
    select = ["id:usage/insert/2/input", "live:0.2"]
    trial = ["id:usage/plugin/lab.raise/input", "live:0.3"]
    state, preview = launch("preview", 1, "dark", [
        *select, f"targets:{work}/options.json", f"snap:{proof}/insert-options.png",
        "id:usage/plugin/lab.offset/input", "live:0.25", f"targets:{work}/rejected.json",
        "id:usage/back", *trial])
    assert state["revision"] == rev and "usage/apply" not in controls("rejected")
    shown = {k for k in controls("options") if k.startswith("usage/plugin/")}
    assert shown == {"usage/plugin/lab.offset/input", "usage/plugin/lab.raise/input"}
    members = {k: v["value"] for k, v in preview.items() if k.startswith("usage/member/")}
    assert members == {"usage/member/2/pick": "stations  /  a", "usage/member/3/rows/@L/pick": "stations  /  a",
                       "usage/member/3/rows/@R/pick": "stations  /  b"}, preview
    assert preview["usage/apply"]["available"] and disk.stamp(folder) == original
    state, pair = launch("review", 1, "dark", [*select, *trial, "id:usage/review", "live:0.3",
                        f"targets:{work}/owner.json", "id:usage/next"])
    for visible, oid, values in [(controls("owner"), 2, (6, 13)), (pair, 3, (12, 26))]:
        assert visible["usage/target"]["label"].startswith(f"#{oid} "), visible
        assert visible["usage/difference"]["label"] == "此处取样有变化"
        assert tuple(json.loads(visible["usage/"+k]["value"])["sum"]
                     for k in ("before", "after")) == values
    assert state["revision"] == rev and disk.stamp(folder) == original
    with client() as c:
        s = space(c)
        steps = [{"op": "create", "as": "gain", "plugin": "lab.raise", "values": {"input": 1}},
                 {"op": "rebind", "id": 2, "path": "/input", "from": 1, "to": "gain"}]
        for item in (dict(id=2, path="/pick", key="a"), dict(id=3, path="/rows/@L/pick", key="a"),
                     dict(id=3, path="/rows/@R/pick", key="b")):
            steps.append(dict(op="patch", id=item["id"], patches=[
                dict(op="replace", path=item["path"], value=item["key"])]))
        compared = c.call("transaction", space=s, revision=rev, preview=True, steps=steps, target=3,
                          stats=True, includeBefore=True)["sample"]
        assert compared["revision"] == rev and compared["comparison"]["changed"]
        assert compared["comparison"]["original"]["value"] == json.loads(pair["usage/before"]["value"])
        assert compared["value"] == json.loads(pair["usage/after"]["value"])
        assert len(compared["stats"]["samples"]) > len(compared["comparison"]["beforeStats"]["samples"])
        result["comparison"] = compared
    state, _ = launch("undo", 1, "light", [*select, *trial, "id:usage/apply", "live:0.4", "id:studio/undo"])
    restored = disk.read(folder)
    assert state["revision"] == rev + 2 and restored["comps"] == initial["comps"]
    assert restored["next"] == initial["next"] + 1
    with client() as c:
        assert sample(c) == 12

    rev += 2
    state, after = launch("conflict", 1, "dark", [
        *select, *trial, "id:usage/review", "live:0.3", f"targets:{work}/pending.json"], update=True)
    assert state["revision"] == rev+1 and not {"usage/apply", "usage/difference", "usage/after"}.intersection(after), state
    assert disk.read(folder)["next"] == restored["next"]

    state, _ = launch("chain", 1, "light", [*select, *trial, "id:usage/apply"])
    inserted = state["id"]
    assert state["revision"] == rev+2 and inserted == restored["next"], state
    with client() as c:
        s = space(c)
        assert sample(c) == 26
        assert c.call("read", space=s, id=inserted)["value"] == {"input": 1, "amount": 7}
        assert c.call("read", space=s, id=2)["value"] == {"input": inserted, "pick": "a", "amount": 1}
        assert c.call("read", space=s, id=3)["value"] == initial["comps"]["3"]["values"]
    state, _ = launch("one", 3, "dark", [
        "id:usage/insert/3/rows/@L/input", "live:0.2", *trial,
        f"targets:{work}/choice.json", "id:usage/apply"])
    confirm = controls("choice")
    assert [k for k in confirm if k.startswith("usage/member/")] == ["usage/member/3/rows/@L/pick"]
    assert state["revision"] == rev+3 and state["id"] == inserted+1, state
    with client() as c:
        assert sample(c) == 33
        value = c.call("read", space=space(c), id=3)["value"]
        assert value["rows"] == [row("L", inserted+1, "a"), row("R", 2, "b")]
    result.update(original=12, afterChain=26, afterOne=33, confirmed=members)
    save(proof / "insert-plugin.json", result)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        run(options(), Path(tmp), Path(os.environ["CUTRANS_PROOF_DIR"]))
