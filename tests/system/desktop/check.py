"""Exercise the NanoUI window and the real host with a fresh, isolated home."""
import argparse
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import disk
from desktop.composed import check_composed

ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from freeze import compiler, compare, files, kit, release, require, save, sha


def build(observers):
    prefix = Path(os.environ["CUTRANS_TASK_DIR"]) / "build"
    step = "observers" if observers else "install"
    subprocess.run(["zig", "build", "--build-file", HERE / "build.zig", "--prefix", prefix, step],
                   cwd=ROOT, check=True)
    return prefix / ("bin/cutrans-observers" if observers else "bin/cutrans-desktop")


def dependencies():
    if release.exists():
        sdk = release / "SDK"
        runtime = release / "Runtime" / compiler
        frozen = json.loads((release / "frozen.json").read_bytes())
        compare(files(sdk), frozen["sdk"], "SDK")
        compare(files(runtime.parent), frozen["runtime"], "Runtime")
    else:
        sdk = kit
        require("CUTRANS_RUNTIME" in os.environ, "冻结前请用 CUTRANS_RUNTIME 指定运行组件的绝对路径")
        runtime = Path(os.environ["CUTRANS_RUNTIME"])
    require(runtime.is_absolute() and sha(runtime) == runtime.with_suffix(".dylib.sha256").read_text().strip(),
            "运行组件路径或摘要不符")
    subprocess.run(["codesign", "--verify", "--strict", runtime], check=True)
    return sdk, runtime


def exercise(exe, host, root, show, layout_only, observers):
    sdk, runtime = dependencies()
    home = root / "profile"
    env = dict(os.environ, HOME=str(root), TMPDIR=str(root) + "/",
               CUTRANS_HOME=str(home), CUTRANS_RUNTIME=str(runtime))
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    sys.path.insert(0, str(sdk))
    from service_fixture import prepare_services
    prepare_services(host, home, env=env)
    if observers:
        result = check_composed(exe, host, sdk, root, env, proof, observers=True)
        print(result)
        save(proof / "observers32.json", result)
        return
    if layout_only:
        result = check_composed(exe, host, sdk, root, env, proof, show)
        if not show:
            save(proof / "layout32.json", result)
        return

    def pack(name):
        archive = root / (name + ".cti")
        folder = HERE.parent / "fixtures" / name if name == "demo.rows" else sdk / "example" / name
        subprocess.run([sys.executable, "-B", sdk / "pack.py", folder, archive],
                       check=True, cwd=root, env=env, stdout=subprocess.DEVNULL)
        return archive

    archive = pack("demo.rows")
    command = [exe, "--environment", "刻度练习"]
    create = ["--install", archive, "--create", "demo.rows"]
    if show:
        subprocess.run(command + create, cwd=root, env=env, check=True)
        return

    doc = home / "Environments/刻度练习"
    report = {"desktop": sha(exe), "host": sha(host), "archive": sha(archive),
              "runtime": sha(runtime), "steps": {}}

    def stamp():
        return disk.stamp(doc)

    def run(label, revision, levels, script=None, *, first=False, preview=False, selected=True,
            keep=False, unchanged=False):
        before = stamp() if unchanged else None
        cmd = command + (create if first else ["--id", "1"])
        if script is None:
            cmd += ["--nanoui-hidden"]
        else:
            png = (proof if keep else root) / (label + ".png")
            cmd += [f"--nanoui-snapshot={png}", "--nanoui-dark", "--nanoui-script=" + script]
        data = subprocess.check_output(cmd, cwd=root, env=env, timeout=50)
        result = json.loads(data)
        state = disk.read(doc)
        comp = state["comps"]["1"]
        values = comp["values"]
        rows = values["rows"]
        require(set(comp) == {"plugin", "values", "id", "title"}, f"{label} 合成字段错误")
        require(set(values) == {"factor", "rows"} and values["factor"] == .5, f"{label} 误改其它字段")
        require([row["$id"] for row in rows] == ["a", "b"], f"{label} 对象键变化")
        actual = [row["level"] for row in rows]
        require(result["id"] == 1 and result["selected"] == (["a", "b"] if selected else []),
                f"{label} 选中对象错误 {result['selected']}")
        require(result["preview"] == preview, f"{label} 预览状态错误")
        require(result["revision"] == state["revision"] == revision, f"{label} 修订错误 {state['revision']}")
        require(all(math.isclose(x, y) for x, y in zip(levels, actual)), f"{label} 数值错误 {actual}")
        projection = result["observation"]
        require(projection["revision"] == revision and math.isclose(projection["value"]["sum"], sum(levels)),
                f"{label} 投影错误 {projection['value']}")
        rendered = result["display"].split()
        require(rendered[0] == "sum" and math.isclose(float(rendered[1]), 1.1 if preview else sum(levels)),
                f"{label} 显示值错误 {result['display']}")
        if unchanged:
            require(stamp() == before, f"{label} 意外写盘")
        report["steps"][label] = dict(revision=revision, levels=actual, value=projection["value"],
                                      selected=result["selected"], preview=preview, display=result["display"],
                                      verifiedNoWrite=unchanged)
        print(label, report["steps"][label], flush=True)
        return {item["label"]: (item["x"], item["y"]) for item in result["controls"]}

    initial = [.8, .1]
    edited = [.9, .2]
    select = "click:左;mods:shift;click:右;mods:;"
    run("window", 1, initial, first=True, selected=False)
    controls = run("selection", 1, initial, select, keep=True, unchanged=True)
    x, y = controls["读数"]
    drag = select + f"down:{x},{y};move:{x+5},{y};move:{x+10},{y};"
    run("preview", 1, initial, drag, preview=True, keep=True, unchanged=True)
    run("cancel", 1, initial, drag + "key:escape;up", unchanged=True)
    run("noChange", 1, initial, drag + f"move:{x},{y};up", unchanged=True)
    run("drag", 2, edited, drag + "up")
    run("reopen", 2, edited, selected=False, unchanged=True)
    absolute = select + "click:多值;type:0.4;key:enter;"
    run("undo", 4, edited, absolute + "chord:cmd+z")
    run("redo", 7, [.4, .4], absolute + "chord:cmd+z;chord:cmd+shift+z", keep=True)
    run("saved", 7, [.4, .4], selected=False, unchanged=True)
    # Install a linked library and a completely different schema. Undoing
    # creation leaves a blank view, whose redo must restore the controls.
    buttons = ";".join(f"at:{controls[key][0]},{controls[key][1]}" for key in ("撤销", "重做"))
    dial = ["--install", pack("demo.scale"), "--install", pack("demo.dial"),
            "--create", "demo.dial", f"--nanoui-snapshot={root / 'dial.png'}",
            "--nanoui-script=chord:cmd+z;chord:cmd+shift+z;click:0.25;type:0.75;key:enter;" + buttons]
    for options in (dial, ["--id", "2", "--nanoui-hidden"]):
        result = json.loads(subprocess.check_output(command + options, cwd=root, env=env, timeout=50))
        require(result["id"] == 2 and result["revision"] == 13, "撤销创建或重做失败")
        require(result["observation"]["value"] == dict(fraction=.75, reading=.75), "依赖库投影错误")
    report["steps"]["dial"] = {"revision": result["revision"], "value": result["observation"]["value"]}
    run("original", 13, [.4, .4], selected=False, unchanged=True)
    # Hand off the environment only after the first writer has released its
    # lock. A separate MCP process must observe, edit and save the same work.
    sys.path.insert(0, str(sdk))
    from client import Client
    client = Client(host, home=home, mode="isolated")
    client.env.update(env)
    with client as mcp:
        space = mcp.call("open", environment="刻度练习")["space"]
        prior = mcp.call("observe", space=space, id=1)
        require(prior["revision"] == 13 and prior["value"] == {"sum": .8}, "MCP 读回桌面投影失败")
        values = mcp.call("read", space=space, id=1, revision=13)["value"]
        require([row["level"] for row in values["rows"]] == [.4, .4], "MCP 读回桌面参数失败")
        values["rows"][0]["level"] = .6
        write = mcp.call("write", space=space, id=1, revision=13, values=values)
        require(write["revision"] == 14, "MCP 修改没有提交")
        report["steps"]["mcp"] = dict(revision=13, value=prior["value"], written=write["revision"])
    run("from-mcp", 14, [.6, .4], select, unchanged=True)
    report["layout"] = check_composed(exe, host, sdk, root, env, proof)
    save(proof / "desktop32.json", report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, help="已构建的 cutrans-desktop，省略则在托管任务内构建")
    parser.add_argument("--host", type=Path, help="MCP 程序，默认为 cutrans-desktop 同级的 cutrans-headless")
    parser.add_argument("--show", action="store_true", help="打开交互演示，关闭窗口后清理临时环境")
    parser.add_argument("--layout", action="store_true", help="仅验证带局部画布、动作和第三方编辑器的样例")
    parser.add_argument("--observers", action="store_true", help="编译运行两个观察者共享编辑空间的测试")
    args = parser.parse_args()
    if not os.environ.get("CUTRANS_SCRATCH_DIR") or (not args.exe and not os.environ.get("CUTRANS_TASK_DIR")):
        parser.error("请通过 tools/dev_task.py run 执行，finish 验收时需指定 --exe")
    if args.observers and (args.show or args.layout):
        parser.error("--observers 是独立测试，与 --show 和 --layout 分开运行")
    exe = args.exe.resolve() if args.exe else build(args.observers)
    host = args.host.resolve() if args.host else exe.with_name("cutrans-headless")
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as directory:
        exercise(exe, host, Path(directory), args.show, args.layout, args.observers)


if __name__ == "__main__":
    main()
