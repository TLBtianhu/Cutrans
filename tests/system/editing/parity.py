"""Check MCP projections, commits, undo and reopen against current editing semantics."""
import argparse
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services

ROOT = Path(__file__).resolve().parents[3]
SDK = ROOT / "sdk"
PACKAGES = (SDK / "example/demo.scale", SDK / "example/demo.dial",
            ROOT / "tests/system/fixtures/demo.rows")
sys.path[:0] = [str(SDK), str(ROOT / "tools")]
from client import Client, ToolError
from freeze import compiler, release, require, save, sha


def packages(work):
    paths = []
    for source in PACKAGES:
        path = work / (source.name + ".cti")
        subprocess.run([sys.executable, "-B", SDK / "pack.py", source, path],
                       env=dict(os.environ, HOME=str(work), TMPDIR=str(work) + "/"), cwd=work,
                       check=True, stdout=subprocess.DEVNULL)
        paths.append(path)
    return paths


def equal(label, actual, expected):
    if actual != expected:
        raise AssertionError(f"{label} 预期 {expected!r}，实际 {actual!r}")


def rejected(client, op, **kwargs):
    try:
        client.call(op, **kwargs)
    except ToolError as exc:
        require(exc.payload.get("err") and exc.payload.get("message"), f"{op} 缺少错误说明")
        return exc.payload["message"]
    raise AssertionError(f"{op} 意外成功 {kwargs}")


def exercise(exe, home, archives, runtime):
    home.mkdir()

    prepare_services(exe, home / 'cutrans', runtime=runtime)
    def session():
        client = Client(exe, home=home / "cutrans", mode="isolated")
        client.env.update(HOME=str(home), TMPDIR=str(home) + "/", CUTRANS_RUNTIME=str(runtime))
        return client

    def state():
        result = c.call("state", space=s)
        # Ignore transient views, observation handles and per-process space IDs.
        comps = {key: dict(plugin=item["plugin"], values=item["values"])
                 for key, item in result["comps"].items()}
        return result["revision"], comps

    def observe(target, **request):
        return c.call("observe", space=s, id=target, request=request)["value"]

    def patch(path, value, revision):
        return dict(space=s, id=rows, revision=revision,
                    patches=[dict(op="replace", path=path, value=value)])

    def edit(op, expected_revision, **kwargs):
        reply = c.call(op, space=s, **kwargs)
        equal(op, reply["revision"], expected_revision)
        return reply

    checkpoints = {}
    with session() as c:
        for archive in archives:
            equal("install", c.call("install", path=str(archive))["name"], archive.stem)
        c.call("env.create", environment="主刻度")
        s = c.call("open", environment="主刻度")["space"]
        equal("新环境", state(), (0, {}))
        dial = edit("create", 1, plugin="demo.dial")["id"]
        rows = edit("create", 2, plugin="demo.rows")["id"]
        checkpoints["defaults"] = state()
        equal("刻度默认值", observe(dial), dict(fraction=.25, reading=.25))
        edit("action", 3, id=dial, plugin="demo.dial", name="set", args=dict(value=.75))
        equal("依赖库换算", observe(dial, unit="percent"), dict(fraction=.75, reading=75))
        edit("action", 4, id=rows, plugin="demo.rows", name="copy",
             args=dict(source="a", destination="b"))
        require(math.isclose(observe(rows)["sum"], 1.2), "复制动作后的读数应为 0.8 + 0.4")
        checkpoints["actions"] = state()
        rev, comps = checkpoints["actions"]
        original = comps[str(rows)]["values"]
        rejected(c, "action", space=s, id=rows, plugin="demo.rows", name="copy",
                 args=dict(source="a", destination="a"))
        rejected(c, "patch", **patch("/rows/0/level", 1.25, rev))
        equal("拒绝后内容和修订不变", state(), checkpoints["actions"])

        # Both clients started from the same revision. Repeating an accepted
        # value is a no-op, while a divergent edit must leave the state intact.
        first = patch("/rows/0/level", .625, rev)
        equal("改读数", c.call("patch", **first)["revision"], 5)
        rename = patch("/rows/@a/name", "左声道", rev)
        equal("独立字段合并", c.call("patch", **rename)["revision"], 6)
        checkpoints["merged"] = state()
        message = rejected(c, "patch", **patch("/rows/0/level", .5, rev))
        require("/rows/@a/level" in message, f"冲突未指向原对象 {message}")
        equal("同字段冲突", state(), checkpoints["merged"])
        equal("相同读数重试", c.call("patch", **first)["revision"], 6)

        edit("write", 7, id=rows, revision=rev, values=dict(original, factor=.75))
        checkpoints["write"] = state()
        edit("undo", 8)
        equal("撤销整份写入", state(), (8, checkpoints["merged"][1]))
        edit("redo", 9)
        equal("重做整份写入", state(), (9, checkpoints["write"][1]))

        # Index 0 in the previous revision means row a even after reordering.
        rev, comps = state()
        current = comps[str(rows)]["values"]
        edit("write", 10, id=rows, revision=rev, values=dict(current, rows=current["rows"][::-1]))
        move = patch("/rows/0/name", "左声道改名", rev)
        equal("重排后按旧下标修改", c.call("patch", **move)["revision"], 11)
        checkpoints["saved"] = state()
        expected = [{"$id": "b", "level": .4, "name": "右"},
                    {"$id": "a", "level": .625, "name": "左声道改名"}]
        saved = checkpoints["saved"][1][str(rows)]["values"]
        equal("旧下标跟随对象", saved, dict(factor=.75, rows=expected))

    # After a process restart both environments share installed packages,
    # but have different compositions, revisions and stored values.
    with session() as c:
        c.call("env.create", environment="副刻度")
        s = c.call("open", environment="副刻度")["space"]
        equal("第二环境", state(), (0, {}))
        other = edit("create", 1, plugin="demo.dial", values=dict(amount=.5))["id"]
        checkpoints["other"] = state()
    with session() as c:
        s = c.call("open", environment="主刻度")["space"]
        equal("主环境重开", state(), checkpoints["saved"])
        equal("重开后依赖库换算", observe(dial, unit="percent"), dict(fraction=.75, reading=75))
        require(math.isclose(observe(rows)["sum"], 1.025), "重开后读数应为 0.4 + 0.625")
    with session() as c:
        s = c.call("open", environment="副刻度")["space"]
        equal("第二环境重开", state(), checkpoints["other"])
        equal("第二环境值", observe(other), dict(fraction=.5, reading=.5))
    return checkpoints


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    parser.add_argument("--runtime", type=Path, default=release / "Runtime" / compiler)
    args = parser.parse_args()
    if "CUTRANS_SCRATCH_DIR" not in os.environ:
        parser.error("请通过 tools/dev_task.py run 或 finish 执行")
    exe, runtime = args.executable.resolve(), args.runtime.resolve()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        work = Path(tmp)
        archives = packages(work)
        checkpoints = exercise(exe, work / "home", archives, runtime)
        report = {"host": sha(exe), "runtime": sha(runtime),
                  "packages": {path.stem: sha(path) for path in archives},
                  "revisions": {key: rev for key, (rev, _) in checkpoints.items()}}
    save(Path(os.environ["CUTRANS_PROOF_DIR"]) / "parity32.json", report)
    print("MCP 合成值、投影、冲突、撤销重做和双环境重开均通过", report["revisions"], flush=True)


if __name__ == "__main__":
    main()
