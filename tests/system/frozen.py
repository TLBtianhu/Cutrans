"""Verify an empty host first, then add LLVM services outside the signed bundle."""
import argparse
import errno
import json
import os
from pathlib import Path
import runpy
import shutil
import socket
import subprocess
import sys
import tempfile
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
from freeze import (app, archive, banner, binary, check_signatures, compiler, embedded, headless, release,
                      require, root, save, sha, verify, version)

# The recipient runs under a separate OS profile. Compare the rebuilt Mach-O instructions.
sys.path.insert(0, str(root / "tests/isolation"))
from clean import command as isolated, native, recipient_env
import disk


def invoke(work, env, exe, *args, packets=(), restrict=False):
    data = "".join(json.dumps(packet, ensure_ascii=False) + "\n" for packet in packets)
    command = isolated(exe, work) if restrict else [exe]
    return subprocess.check_output([*command, *args], input=data, text=True, cwd=work, env=env, timeout=60).strip()


def author_environment(folder):
    return dict(os.environ, HOME=str(folder), TMPDIR=str(folder) + "/", CUTRANS_SCRATCH_DIR=str(folder),
                CLANG_MODULE_CACHE_PATH=str(folder/"modules"),
                ZIG_LOCAL_CACHE_DIR=str(folder/"local"), ZIG_GLOBAL_CACHE_DIR=str(folder/"global"))


def services(base, work):
    # The host build has already been signed. Use a separate author directory
    # containing only the released SDK and the installable service sources.
    names = ["ct.ui.canvas", "ct.ui.schema", "ct.gui", "ct.mcp", "ct.png", "ct.wav"]
    author = work / "service-author"
    out = author / "packages"
    if not out.exists():
        author.mkdir()
        with zipfile.ZipFile(base / archive) as public:
            public.extractall(author)
        source = author / "plugins"
        # Service packages can also require public types from the frozen kit.
        for name in names:
            shutil.copytree(root / "plugins/src" / name, source / "src" / name)
        shutil.copytree(author / "SDK/deps", source / "src", dirs_exist_ok=True)
        subprocess.run([sys.executable, "-B", root / "tools/plugins/factory.py", "--services",
                        "--plugins", source, "--sdk", author / "SDK", "--out", out],
                       env=author_environment(author), cwd=author, check=True)
    index = json.loads((out / "index.json").read_bytes())
    require({p.stem for p in out.glob("*.cti")} == set(index) and
            {name for name, row in index.items() if row["services"]} == set(names),
            "外置服务包清单不符")
    return {name: out / (name + ".cti") for name in index}


def install(work, env, exe, packages, restrict=False):
    packets = [dict(op="install", args=dict(path=str(path))) for path in packages.values()]
    packets.append(dict(op="service.list", args={}))
    replies = [json.loads(line) for line in invoke(work, env, exe, "run", "--isolated",
                                                    packets=packets, restrict=restrict).splitlines()]
    require(len(replies) == len(packets), "安装回包数不符")
    for name, result in zip(packages, replies):
        require(result.get("abi") == 49 and result.get("name") == name, f"安装失败 {name} {result}")
    available = sorted(x["name"] for x in replies[-1]["services"])
    expected = {r["name"] for r in replies[:-1] if r.get("services")}
    require(set(available) == expected, f"服务清单不符 {available}")
    return available


def mcp(work, env, exe, name, create):
    requests = [
        dict(id=1, method="initialize", params=dict(protocolVersion="2025-11-25", capabilities={},
                                                   clientInfo=dict(name="cutrans-test", version=version))),
        dict(method="notifications/initialized"),
        dict(id=2, method="tools/list", params={}),
        dict(id=3, method="tools/call", params=dict(name="env.create" if create else "open",
                                                    arguments=dict(environment=name))),
    ]
    data = invoke(work, env, exe, "mcp", "--isolated",
                  packets=[dict(request, jsonrpc="2.0") for request in requests])
    replies = [json.loads(line) for line in data.splitlines()]
    require([r["id"] for r in replies] == [1, 2, 3] and all(r["jsonrpc"] == "2.0" for r in replies),
            f"MCP 响应编号或协议不符 {exe}")
    init, tools, result = [r["result"] for r in replies]
    require(init["serverInfo"]["version"] == version and init["protocolVersion"] == "2025-11-25",
            f"握手版本不符 {exe}")
    names = [tool["name"] for tool in tools["tools"]]
    require(set(names) >= {"install", "env.create", "open", "state", "create", "observe", "patch", "candidates", "playback.start", "env.flush",
                           "service.list", "service.call", "view.create", "view.list", "view.attach", "view.detach", "view.close", "view.update",
                           "view.entries", "view.store", "view.recall", "view.bind", "view.forget",
                           "view.read", "view.write", "view.patch", "view.batch", "view.save", "view.open", "view.saved", "view.flush",
                           "view.remember", "view.resume", "runtime.resources", "runtime.trim", "runtime.prepare",
                           "transaction", "impact", "capabilities",
                           "frame.get", "frame.targets", "frame.point", "frame.list", "frame.release", "frame.watch", "frame.show"}
            and len(set(names)) == len(names) == 102, f"工具缺失或重名 {exe} {names}")
    require(not result.get("isError"), f"创建或打开失败 {exe} {result}")
    if not create:
        require(json.loads(result["content"][0]["text"])["space"], "无法重开刚创建的环境")
    return tools["tools"]


def exercise(base, work):
    desktop, cli = [base / app / name for name in (binary, headless)]
    home = work / "用户 空目录"
    home.mkdir()
    # Run with a minimal environment, including neither the developer PATH nor
    # any workspace-specific CUTRANS_* defaults. This is a smoke test, not a sandbox.
    clean = dict(HOME=str(home), CFFIXED_USER_HOME=str(home), TMPDIR=str(work) + "/", PATH="/no-tools")
    for exe in (desktop, cli):
        require(invoke(work, clean, exe, "--version") == banner, f"版本不符 {exe}")
    first = json.loads(invoke(work, clean, desktop, "--nanoui-hidden"))
    require(first["zone"] == "home" and first["windows"] == 1 and first["packages"] == 0 and
            not first["space"] and not first["message"], f"空首页状态错误 {first}")
    device = first["device"]
    require(device["state"] == "closed" and not any(device[k] for k in
            ("generation", "creates", "starts", "streams", "callbacks")), "空首页提前启动了输出设备")
    desktop_home = home / "Library/Application Support/Cutrans-49"
    require(not list((desktop_home / "Environments").iterdir())
            and not list((desktop_home / "Packages").iterdir()), "空首页意外写入环境或插件")
    profile = home / "独立 MCP"
    env = dict(clean, CUTRANS_HOME=str(profile))
    initial = json.loads(invoke(work, env, cli, "run", "--isolated", packets=[dict(op="service.list", args={})]))
    require(initial["services"] == [], f"空宿主意外提供了已安装服务 {initial}")
    resources = json.loads(invoke(work, env, cli, "run", "--isolated", packets=[dict(op="runtime.resources", args={})]))
    require("entries" not in resources and "entryPage" not in resources and not resources["requests"] and not resources["device"]["generation"],
            "空运行时不应预热任何未使用的实例")
    require(not any(resources[k] for k in ("bytes", "knownBytes", "estimatedBytes", "unknownCount"))
            and resources["cache"]["currentBytes"] == resources["detached"]["bytes"] == resources["scratch"]["bytes"] == 0
            and not ({"cpuBytes", "gpuBytes", "budgetCpuBytes", "budgetGpuBytes"} & resources.keys()),
            "空运行时的分配、交付或预算不符")
    absent = json.loads(invoke(work, env, cli, "mcp", "--isolated",
                               packets=[dict(jsonrpc="2.0", id=7, method="ping")]))
    require(absent.get("error", {}).get("code") == -32000, f"缺少 MCP 服务时未明确报错 {absent}")
    source = services(base, work)
    install_services = runpy.run_path(str(work / "service-author/SDK/client.py"))["install_services"]
    providers = install_services(cli, profile, source["ct.mcp"].parent, env=env, services=["mcp"])
    name = "跨入口验收"
    tools = mcp(work, env, desktop, name, True)
    path = profile / "Environments" / name
    empty = disk.read(path)
    require(empty["revision"] == 0 and not empty["comps"] and not empty["packages"], "新环境非空")
    before = disk.stamp(path)
    require(mcp(work, env, cli, name, False) == tools, "桌面与无界面工具清单不一致")
    answer = invoke(work, env, cli, "run", "--isolated", packets=[dict(op="open", args=dict(environment=name))])
    require(json.loads(answer)["space"], "run 入口无法重开环境")
    require(before == disk.stamp(path), "重开环境意外写盘")
    require(set(disk.packages(profile)) == {"ct.mcp"}, "安装 MCP 引入了其他包")
    print(f"空用户首页、无服务 run、单装 MCP、两入口 {len(tools)} 个工具声明和重开通过")
    return dict(version=banner, binary=sha(desktop), headless=sha(cli), compiler=sha(base / embedded / compiler),
                hidden=True, homeDevice=device, bareResources=resources, bareServices=initial["services"], absentMcp=absent["error"]["code"], providers=providers,
                tools=sorted(t["name"] for t in tools), emptyRevision=0, reopenUnchanged=True)


def controls(work, sdk):
    """Compare the same OS calls outside and inside the recipient's sandbox."""
    area = work / "control"
    area.mkdir()
    probe = area / "check"
    subprocess.run(["/usr/bin/xcrun", "clang", "-O2", "-fno-modules", root / "tests/isolation/isolation.c",
                    "-o", probe], env=dict(os.environ, TMPDIR=str(work) + "/"), check=True)
    developer = Path(subprocess.check_output(["/usr/bin/xcode-select", "-p"], text=True).strip())
    paths = {"zig": Path(shutil.which("zig")).resolve(), "clang": "/usr/bin/clang",
             "xcrun": "/usr/bin/xcrun", "appleClang": developer / "usr/bin/clang",
             "appleSDK": Path(subprocess.check_output(["/usr/bin/xcrun", "--show-sdk-path"],
                                                       text=True).strip()) / "usr/include/stdio.h",
             "SDK": sdk / "api/Cutrans.h", "workspace": root / "build.zig",
             "self": probe}
    results = {}
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(4)
        port = str(listener.getsockname()[1])
        for name, cmd in (("baseline", [probe]), ("offline", isolated(probe, area))):
            data = subprocess.check_output([*cmd, port, port, *paths.values()], cwd=area,
                                           env=recipient_env(area), timeout=15)
            result = results[name] = json.loads(data)
            result.update(zip(paths, result.pop("reads")))
            for key, status in result.items():
                denied = name == "offline" and key != "self"
                require(status in ((errno.EPERM, errno.EACCES) if denied else (0,)),
                        f"系统隔离对照不符 {name} {key} {status}")
    return results


def offline(base, work):
    """Compile on the author side, then cold install and rebuild in the isolated signed GUI."""
    author, stage = work / "author", work / "recipient"
    author.mkdir()
    sdk = author / "SDK"
    with zipfile.ZipFile(base / archive) as public:
        public.extractall(author)
    checks = controls(work, sdk)
    author_env = author_environment(author)
    shutil.copytree(base / app, stage / app)
    require(list(stage.iterdir()) == [stage / app], "隔离验收只复制应用")
    check_signatures(stage)
    exe = stage / app / binary
    require(sha(exe) == sha(base / app / binary) and sha(stage / embedded / compiler) ==
            sha(base / embedded / compiler), "隔离副本与交付物不符")
    external = {name: Path(shutil.copy(path, stage)) for name, path in services(base, work).items()}
    packages = []
    for name in ("demo.scale", "demo.dial"):
        package = author / (name + ".cti")
        deps = ["--lib", sdk / "example" / "demo.scale"] if name == "demo.dial" else []
        subprocess.run([sys.executable, "-B", sdk / "pack.py", sdk / "example" / name, package, *deps],
                       cwd=author, env=author_env, check=True, stdout=subprocess.DEVNULL)
        packages.append(Path(shutil.copy(package, stage)))
    # No runtime override or sibling directories. The signed app must find
    # its own compiler even with the original release inaccessible.
    env = recipient_env(stage)
    profile = Path(env["CUTRANS_HOME"])
    require(not profile.exists(), "初始目录已有用户数据")
    cli = stage / app / headless
    providers = install(stage, env, cli, external, restrict=True)
    require(set(disk.packages(profile)) == set(external), "独立安装回执不匹配")
    cases = dict(gui=dict(width=1200, height=800, dark=True, id=1, route="", event=""),
                 canvas=dict(width=400, height=200, aspect=1),
                 schema=dict(schema=dict(type="object", fields={}), ui=None, plugin="demo.dial"))

    def launch(*args):
        packets = [dict(op="service.call", args=dict(service=name, input=value))
                   for name, value in cases.items()]
        result = invoke(stage, env, cli, "run", "--isolated", packets=packets, restrict=True)
        gui, canvas, schema = [json.loads(line)["value"] for line in result.splitlines()]
        require(gui["root"]["kind"] == "row" and "tabs" not in gui and gui["route"]==gui["openRoute"], "GUI 服务没有返回首屏组件树")
        require(canvas == dict(x=100, y=0, width=200, height=200), "Canvas 服务坐标不符")
        require(schema == {"layout": None}, "Schema 服务没有返回自动布局")
        ping = json.loads(invoke(stage, env, cli, "mcp", "--isolated",
                                 packets=[dict(jsonrpc="2.0", id=7, method="ping")], restrict=True))
        require(ping.get("id") == 7 and ping.get("result") == {}, f"离线 MCP 未响应 {ping}")
        command = [*isolated(exe, stage), "--environment", "离线验收", *args, "--nanoui-hidden"]
        response = json.loads(subprocess.check_output(command, env=env, cwd=stage, timeout=60))
        require(response["revision"] == 1 and response["id"] == 1 and
                response["observation"]["value"] == {"fraction": .25, "reading": .25},
                "离线刻度盘结果错误")
        code = native(profile)
        require(any(name.endswith(".dylib") for name in code), "没有生成本机插件")
        return code

    cold = launch("--install", packages[0], "--install", packages[1], "--create", "demo.dial")
    # Keep the old cache and all input archives outside the permitted root.
    (profile / "Cache").rename(work / "cold")
    for package in [*packages, *external.values()]:
        package.unlink()
    again = launch("--id", "1")
    require({k: v["text_sha256"] for k, v in cold.items()} == {k: v["text_sha256"] for k, v in again.items()},
            "离线重编后的机器指令变化")
    # Delete only the moved copy's runtime and check that no neighbouring
    # runtime, SDK or accidentally inherited setting can mask corruption.
    (stage / embedded).rename(stage / "Runtime")
    missing = subprocess.run([*isolated(stage / app / headless, stage), "run", "--isolated"],
                             env=dict(env, CUTRANS_RUNTIME=str(stage / "Runtime" / compiler)),
                             cwd=stage, input=b"", capture_output=True, timeout=15)
    require(missing.returncode != 0 and b"MissingLibraryDigest" in missing.stderr,
            "丢失内嵌组件时未给出预期的错误 " + repr(missing.stderr[:512]))
    print("隔离探针对照、独立 SDK 打包、单独移动签名应用、冷装和断网重编通过", flush=True)
    result = dict(binary=sha(exe), compiler=sha(base / embedded / compiler), archive=sha(base / archive),
                  appOnly=True, explicitRuntime=False, missingEmbeddedRejected=True,
                  controls=checks, cold=cold, rebuilt=again, isolation="macOS sandbox-exec",
                  services=providers, calls=[*cases, "mcp"], serviceHashes={k: sha(v) for k,v in services(base, work).items()})
    save(Path(os.environ["CUTRANS_PROOF_DIR"]) / "offline.json", result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", type=Path, default=release)
    args = parser.parse_args()
    if not os.environ.get("CUTRANS_SCRATCH_DIR"):
        parser.error("请在托管任务内运行")
    base = args.dir.resolve()
    record = verify(base)
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        work = Path(tmp)
        result = exercise(base, work)
        require(result == record["acceptance"], "发行入口与冻结时的检查结果不符")
        offline(base, work)
    verify(base)
    save(Path(os.environ["CUTRANS_PROOF_DIR"]) / "frozen.json", result)


if __name__ == "__main__":
    main()
