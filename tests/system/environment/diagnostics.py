"""Compare an invalid CUT across MCP, the desktop and a fresh offline open.

Run in a managed task. For a development build specify --host, --desktop,
--runtime and --sdk. With no arguments use the current signed release.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import disk
from editing.cut_slow import options, save, sha
from editing.transactions import packages, row, FORWARD, PLUGIN
from service_fixture import prepare_services


def run(args, work, proof):
    sys.path.insert(0, str(args.sdk))
    from client import Client, ToolError

    home = work / "user"
    folder = home / "Environments" / "读数"
    env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/",
               CUTRANS_RUNTIME=str(args.runtime), CUTRANS_HOME=str(home))
    prepare_services(args.host, home, env=env)
    result = dict(host=sha(args.host), desktop=sha(args.desktop), errors={})

    def client():
        c = Client(args.host, mode="isolated", home=home)
        c.env.update(env)
        return c

    def check(error, *parts):
        assert all(part in error for part in parts), (parts, error)

    def check_sheet(label, *parts):
        controls = json.loads((work / f"{label}.json").read_bytes())
        rows = [item for item in controls if item["id"].startswith("diagnostic/line/")]
        assert len(rows) > 1 and all(r["pixels"] == r["visiblePixels"] for r in rows), rows
        text = "".join(r["value"] for r in rows)
        check(text, *parts, "可选 a")
        result["errors"]["detail-" + label] = text

    def reject(c, label, op, code, *parts, **kw):
        before = disk.files(folder)
        try:
            c.call(op, **kw)
        except ToolError as exc:
            assert exc.payload["err"] == code, exc.payload
            message = exc.payload["message"]
            check(message, *parts)
            result["errors"][label] = message
        else:
            raise AssertionError(label)
        assert disk.files(folder) == before

    def desktop(label, *parts):
        before = disk.files(folder)
        cmd = [args.desktop, "--studio", "--silent", "--nanoui-light",
               f"--nanoui-snapshot={proof}/{label}.png",
               "--nanoui-script=resize:800x580;id:environment/读数;live:0.55;"
               f"resize:540x410;id:studio/diagnostic;id:diagnostic/last;targets:{work}/{label}.json"]
        proc = subprocess.run(cmd, cwd=work, env=env, capture_output=True, text=True, timeout=60)
        assert proc.returncode == 0, (label, proc.stdout, proc.stderr)
        state = json.loads(proc.stdout)
        assert state["zone"] == "home" and not state["layoutIssue"], state
        check(state["message"], *parts)
        check_sheet(label, *parts)
        assert result["errors"]["detail-" + label] == state["message"]
        result["errors"]["gui-" + label] = state["message"]
        assert disk.files(folder) == before

    path = "/rows/@right/pick"
    fragments = (path, "来源 #2", "成员 b", "目录 #1")
    with client() as c:
        for pack in packages(args.sdk, work):
            c.call("install", path=str(pack))
        c.call("env.create", environment=folder.name)
        s = c.call("open", environment=folder.name)["space"]

        def create(name, **values):
            return c.call("create", space=s, plugin=name, values=values)["id"]

        assert create(PLUGIN, rows=[row("a"), row("b")]) == 1
        assert create(FORWARD, input=1, pick="a") == 2
        assert c.call("create", space=s, plugin=PLUGIN, title="待检查",
                      values=dict(rows=[row("left", 2, "a"), row("right", 2, "b")]))["id"] == 3
        rev = c.call("env.flush", space=s)["revision"]
        before = c.call("state", space=s)
        change = dict(space=s, id=1, revision=rev, patches=[dict(op="remove", path="/rows/@b")])
        for op in ("preview", "patch"):
            reject(c, op, op, "DanglingMember", "#3", *fragments, **change)
        reject(c, "observe", "observe", "UnknownRequestField", "#3 request /t",
               space=s, id=3, request={"t": 1})
        reject(c, "escape", "observe", "UnknownRequestField", "#3 request /a~1b~0",
               space=s, id=3, request={"a/b~": 1})
        assert c.call("state", space=s) == before
        c.call("close", space=s)
        c.call("env.create", environment="草稿")
        s = c.call("open", environment="草稿")["space"]
        for number in range(1, 5):
            assert create(PLUGIN, amount=number) == number
        c.call("close", space=s)

    first = folder / "Compositions/1.cut"
    last = folder / "Compositions/3.cut"
    raw = first.read_bytes()
    entry = json.loads(raw)
    entry["values"]["rows"].pop()
    save(first, entry)
    holder = json.loads(last.read_bytes())
    holder["values"]["rows"].reverse()
    save(last, holder)
    with client() as c:
        reject(c, "offline", "open", "DanglingMember", "Compositions/3.cut", *fragments, environment=folder.name)
        reject(c, "import", "env.import", "DanglingMember", "Compositions/3.cut", *fragments,
               path=str(folder), environment="副本")
        assert not (folder.parent / "副本").exists()
    desktop("offline", "Compositions/3.cut", *fragments)
    # A different environment would assign fresh IDs 5, 6, 7. The failed
    # draft must not leave files or advance its counter in either folder.
    destination = folder.parent / "草稿"
    original = [disk.stamp(p) for p in (folder, destination)]
    steps = ("resize:1250x780;live:0.3;id:tab/organize;click:跨环境复制;live:0.35;"
             "click:读数;live:0.45;click:待检查;live:0.1;click:复制所选合成;live:0.8;"
             f"resize:640x490;id:organize/diagnostic;targets:{work}/copy.json")
    proc = subprocess.run([args.desktop, "--studio", "--silent", "--environment", "草稿", "--id", "1",
                           "--nanoui-dark", f"--nanoui-snapshot={proof}/copy.png", "--nanoui-script=" + steps],
                          cwd=work, env=env, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    state = json.loads(proc.stdout)
    assert not state["layoutIssue"] and state["revision"] == 4, state
    check_sheet("copy", path, "原合成 #3", "来源 #6", "成员 b", "目录 #7")
    assert original == [disk.stamp(p) for p in (folder, destination)]
    result["copyUnchanged"] = True
    first.write_bytes(raw)
    holder["values"]["rows"][0]["input"] = 99
    save(last, holder)
    with client() as c:
        reject(c, "missing", "open", "MissingComposition", "Compositions/3.cut",
               "/rows/@right/input", "来源 #99", environment=folder.name)
    holder["values"]["rows"][0]["input"] = 2
    holder["values"]["amount"] = 101
    save(last, holder)
    with client() as c:
        reject(c, "range", "open", "AboveMaximum", "Compositions/3.cut", "/amount", environment=folder.name)
    holder["values"]["amount"] = 0
    del holder["values"]["rows"][0]["name"]
    save(last, holder)
    with client() as c:
        reject(c, "incomplete", "open", "IncompleteValues", "Compositions/3.cut",
               "/rows/@right/name", environment=folder.name)
    holder["values"]["rows"][0]["name"] = "同名"
    save(last, holder)
    entry = json.loads(raw)
    entry["values"]["rows"][0]["input"] = 1
    save(first, entry)
    with client() as c:
        reject(c, "cycle", "open", "ReferenceCycle", "Compositions/1.cut",
               "/rows/@a/input", "来源 #1", environment=folder.name)
    first.write_bytes(raw)
    with client() as c:
        s = c.call("open", environment=folder.name)["space"]
        assert c.call("read", space=s, id=3, path=path)["value"] == "b"
        assert c.call("env.flush", space=s)["revision"] == rev + 1
    result["recoveredRevision"] = rev + 1
    save(proof / "diagnostics.json", result)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        run(options(), Path(tmp), Path(os.environ["CUTRANS_PROOF_DIR"]))
