"""Run signed desktop, SDK, media and device regressions in a managed task.

Run without arguments for the full suite. A case name reruns just that case.
The report is only complete once every case passed on the same artifacts.
Use --current-plugins after editing a plugin independently of the signed app.
The studio install case always checks the original offline bundle.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from plugins.factory import FACTORY_COUNT
from freeze import app, binary, build, compiler, headless, release, require, save, sha, verify


def cases(plugins):
    desktop, host = release / app / binary, release / app / headless
    ffmpeg = shutil.which("ffmpeg")
    require(ffmpeg, "可变帧率测试需要支持 libx264 的 ffmpeg")
    return {
        "accept": ("accept.py", "--unit", "--host", host, "--desktop", desktop, "--plugins", plugins),
        "studio": ("desktop/studio.py",),
        "identity": ("desktop/identity.py",),
        "cut": ("editing/cut_slow.py",),
        "protocol": ("protocol/protocol.py",),
        "signals": ("delivery/signal_av.py", "--host", host, "--runtime", release / "Runtime" / compiler,
                    "--sdk", release / "SDK", "--plugins", plugins, "--ffmpeg", ffmpeg),
        # These two harnesses drive NanoUI in-process. Keep their outcomes
        # separate from tests operating on the signed desktop executable.
        "observers": ("desktop/check.py", "--observers", "--host", host),
        "jobs": ("desktop/tasks.py",),
        "frames": ("desktop/gui_frames.py",),
        "pending": ("scheduling/worker_pool.py",),
        "stall": ("playback/stall.py",),
        "monitoring": ("playback/monitoring.py", "--release", release, "--plugins", plugins),
        "visibility": ("views/visibility.py", "--release", release, "--plugins", plugins),
    }


def execute(name, command):
    start = time.monotonic()
    print("Running", name, flush=True)
    tail = ""
    with subprocess.Popen([sys.executable, "-B", HERE / command[0], *command[1:]], cwd=ROOT,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace") as result:
        for line in result.stdout:
            print(line, end="", flush=True)
            tail = (tail + line)[-4096:]
    record = dict(case=name, seconds=round(time.monotonic() - start, 3), returncode=result.returncode)
    if result.returncode:
        record["error"] = tail
    return record


def summarize(proof, seal, records, plugins):
    reports = {}

    def read(name):
        path = proof / (name + ".json")
        reports[name] = sha(path)
        return json.loads(path.read_bytes())

    accepted, desktop, attached = read("executables32"), read("desktop32"), read("attach")
    protocol, studio, identity = read("protocol36"), read("studio/studio"), read("identity/identity")
    frames, pending = read(f"gui-frames-{build}/exchange"), read("yield35")
    stall, av, schema, cut = read("stall-all"), read("signal-av"), read("validator"), read("cut-slow")
    for result in (accepted, desktop, attached, protocol, identity, stall):
        require((result["desktop"], result["host"]) == (seal["binary"], seal["headless"]),
                "报告与签名程序不一致")
    require(studio["binary"] == frames["desktop"] == pending["desktop_sha256"] == seal["binary"]
            and cut["binary"] == seal["binary"] and cut["host"] == seal["headless"]
            and av["host"] == schema["host"] == frames["headless"] == pending["headless_sha256"] == seal["headless"]
            and protocol["sdk"] == seal["archive"] and accepted["runtime"] == seal["compiler"],
            "桌面、SDK 或运行组件与本次冻结不一致")
    packages = accepted["unit"]["packages"]
    require(len(packages) == FACTORY_COUNT and protocol["tools"] == 102, "出厂包或 MCP 工具数量不符")
    require(packages == {f.stem: sha(f) for f in plugins.glob("*.cti")}
            and all(packages[name] == digest for name, digest in av["packages"].items()), "出厂插件摘要不一致")
    effects = read("effects")
    require(len(effects) == 33 and set(effects) == {
        name for name in packages if name.startswith("ct.fx.") and not name.endswith(".editor")
    }, "效果器分块取样未覆盖全部计算包")
    examples = accepted["unit"]["examples"]
    require(examples == protocol["packages"], "ABI 测试与两个 MCP 入口使用的示例包摘要不一致")
    for name in ("monitoring", "visibility/visibility"):
        measured = read(name)
        require(measured["desktop"] == seal["binary"] and
                measured.get("headless", measured.get("host")) == seal["headless"] and
                all(packages.get(k) == v for k, v in measured["packages"].items()),
                "观察者隔离验收与本次程序或插件不符 " + name)
    gui = stall["gui"]
    slot, = [s for s in gui["stalls"] if s["requested_ms"] == 5000]
    metrics = ("copiedBytes", "conversions", "readbacks")
    deltas = {name: {key: frames[name]["duringReview"]["process"][key] -
                          frames[name]["beforeReview"]["process"][key] for key in metrics}
              for name in ("light", "dark")}
    layout = desktop["layout"]
    observers = read("observers32")
    require(observers["retainedObservers"] == 0, "关闭窗口后观察者仍驻留")
    return dict(build=seal["version"], desktop=seal["binary"], headless=seal["headless"], sdk=seal["archive"],
                suites=accepted["suites"], packages=len(packages), examples=examples, guiActions=list(studio["steps"]),
                toolCount=protocol["tools"], effects=len(effects), invalidSchemas=len(schema["rejected"]),
                portable64=dict(dialPercent=protocol["desktopMcp"]["percent"],
                                panning=read("audio-demand")["panning"]),
                stageReflow=identity["reflow"], viewRevisitDelta=deltas,
                signals=dict(cuts=av["h264Cuts"], vfr=av["variableRate"], packageMatch=len(av["packages"])),
                timing=dict(fiveSeconds=slot, frames=gui["stage"]["outputFrames"],
                            slowCut=dict(writeAndReadNs=cut["write_and_read_ns"], draftKept=cut["unsent_draft_kept"]),
                            callbacks=gui["stage"]["callbacks"], underruns=gui["stage"]["underruns"]),
                pending=pending["gui_mcp"], observerProbe=observers,
                coordinates={k: layout[k] for k in ("layout", "third-party", "third-party-action",
                                                    "third-party-undo", "layout-reopen")},
                runs=records, reports=reports)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    shipped = release / "Plugins"
    commands = cases(shipped)
    parser.add_argument("--current-plugins", action="store_true",
                        help="用冻结 SDK 在临时目录重编当前出厂源码。首页离线安装仍核对原始发行。")
    parser.add_argument("cases", nargs="*", help=", ".join(commands))
    args = parser.parse_args()
    if any(k not in commands for k in args.cases):
        parser.error("回归项可选 " + ", ".join(commands))
    if not os.environ.get("CUTRANS_SCRATCH_DIR"):
        parser.error("请通过 tools/dev_task.py run 执行")
    seal = verify()
    if not args.current_plugins:
        return run(args, seal, shipped)
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        plugins = Path(tmp).resolve() / "Plugins"
        build = [sys.executable, "-B", ROOT / "tools/plugins/factory.py", "--sdk", release / "SDK", "--out", plugins]
        subprocess.run(build, check=True, cwd=ROOT)
        os.environ["CUTRANS_SERVICES"] = str(plugins)
        run(args, seal, plugins)


def run(args, seal, plugins):
    commands = cases(plugins)
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]).resolve()
    history = proof / "regression.json"
    identity = {k: seal[k] for k in ("binary", "headless", "archive")}
    identity["plugins"] = sha(plugins / "index.json")
    if args.current_plugins:
        identity["currentSources"] = sha(plugins / "sources.json")
        identity["studioBundle"] = sha(release / "插件仓库/index.json")
    records = []
    if history.exists():
        previous = json.loads(history.read_bytes())
        require(previous["inputs"] == identity, "与此前回归的输入不同，请使用单独的开发任务")
        records = previous["runs"]
    summary_path = proof / "joint-check.json"
    save(summary_path, dict(status="incomplete", inputs=identity))
    for name in args.cases or commands:
        records.append(execute(name, commands[name]))
        save(history, dict(inputs=identity, runs=records))
    latest = {record["case"]: record["returncode"] for record in records}
    failed = [name for name, code in latest.items() if code]
    if failed:
        raise SystemExit("Failed: " + ", ".join(failed))
    if missing := commands.keys() - latest.keys():
        print("Remaining:", ", ".join(sorted(missing)))
        return
    if args.current_plugins:
        subprocess.run([sys.executable, "-B", ROOT / "tools/plugins/factory.py", "--check", "--sdk",
                        release / "SDK", "--out", plugins], check=True, cwd=ROOT)
    summary = summarize(proof, verify(), records, plugins)
    summary["inputs"] = identity
    save(summary_path, summary)
    print("Verified", summary["build"], len(summary["suites"]), "suites,", summary["packages"], "packages")


if __name__ == "__main__":
    main()
