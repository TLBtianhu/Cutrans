"""Run Cutrans 0.49 core, SDK and desktop acceptance in a managed task."""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from freeze import compiler, kit, release, require, save, sha, verify
from plugins.factory import inspect as inspect_package
from sdk_fixture import timed_dial

PYTHON = (sys.executable, "-B")
HERE = ROOT / "tests/system"
RUNTIME = release / "Runtime" / compiler
SUITES = (
    "evaluation/auto_reads",
    "resources/resources",
    "evaluation/validation_scope",
    "evaluation/graph",
    "editing/gestures",
    "packages/catalog",
    "evaluation/evaluation",
    "environment/transfers",
    "environment/folder",
    "environment/versions",
    "environment/assets",
    "scheduling/jobs",
    "editing/local",
    "editing/candidates",
    "evaluation/private_signal",
    "protocol/validator",
    "evaluation/warm",
    "navigation/locate",
    "navigation/navigation",
    "packages/availability",
)
# These need the factory packages. Each has its own profile, so they share the time.
FACTORY = (
    "evaluation/layer_demand",
    "evaluation/audio_demand",
    "packages/effects",
    "packages/music",
    "packages/picture",
    "packages/rig",
    "evaluation/rig_demand",
    "navigation/tracks_location",
    "navigation/clip_location",
    "evaluation/planning",
    "evaluation/impact",
)


def run(*cmd):
    subprocess.run(cmd, check=True, cwd=ROOT)


def pack(source, dest, *flags):
    run(*PYTHON, kit / "pack.py", source, dest, *flags)


def bridge(work, packages):
    # Test the SDK's exported Zig functions against the host's C ABI. Use the
    # actual packaged bitcode so this also covers export-name rewriting.
    modules, examples = [], {}
    for name in ("demo.scale", "demo.dial"):
        package = packages / (name + ".cti")
        if name == "demo.scale":
            spec = json.loads((kit / "example/demo.scale/plugin.json").read_bytes())
            inspect_package(package, spec, "portable64")
        examples[package.name] = sha(package)
        archive = json.loads(package.read_bytes())
        bitcode = work / (name + ".bc")
        bitcode.write_bytes(base64.b64decode(archive["bitcode"], validate=True))
        modules.append(bitcode)
    run("zig", "test", "src/host/bridge_sdk_test.zig", "-lc", "-I", kit / "api", *modules,
        "-cflags", "-Dct_render=rows_render", "-Dct_action=rows_action", "-Dct_draw=rows_draw", "--",
        HERE / "fixtures/demo.rows/plugin.c", "-cflags", "-Dct_render=readout_render", "--",
        HERE / "fixtures/demo.readout/plugin.c")
    return examples


def unit(work, runtime, collection):
    packages = work / "examples"
    packages.mkdir()
    scale, dial = kit / "example/demo.scale", kit / "example/demo.dial"
    for source, libs in ((scale, ()), (dial, (scale,)), (HERE / "fixtures/demo.readout", (dial, scale)),
                         (HERE / "fixtures/demo.rows", ())):
        pack(source, packages / (source.name + ".cti"), *(flag for lib in libs for flag in ("--lib", lib)))
    foreign = work / "linux.cti"
    pack(kit / "example/demo.scale", foreign, "--target", "aarch64-linux-gnu")
    # Before the independent factory build, the SDK examples are themselves
    # a complete, nonempty package graph. Keep the foreign CTI outside it.
    if collection is None:
        collection = packages
    require(collection.is_dir() and any(collection.glob("*.cti")), f"没有可测试的插件 {collection}")
    canvas = Path(os.environ.get("CUTRANS_SERVICES", collection)) / "ct.ui.canvas.cti"
    require(canvas.is_file(), "画布验收需要 --services 或 --plugins 指向独立服务包")
    os.environ.update(CUTRANS_TEST_CANVAS_CTI=str(canvas.resolve()), CUTRANS_TEST_LLVM=str(runtime), CUTRANS_TEST_MODULES_DIR=str(packages),
                      CUTRANS_TEST_MODULES_COLLECTION=str(collection), CUTRANS_TEST_WRONG_TARGET=str(foreign))
    # host/test imports the host suites from the same module root as the application.
    for subject in ("host/test", "ui/bindings", "desktop/clock", "desktop/errors"):
        run("zig", "test", ROOT / ("src/" + subject + ".zig"), "-lc")
    examples = bridge(work, packages)
    run(*PYTHON, HERE / "playback/playback.py", "--unit")
    # Canvas.live uses the dial as a seekable player. Keep the core and
    # ABI tests above on the unmodified static SDK example.
    timed = work / "canvas-input"
    timed.mkdir()
    shutil.copyfile(packages / "demo.scale.cti", timed / "demo.scale.cti")
    pack(timed_dial(kit, timed), timed / "demo.dial.cti", "--lib", scale)
    os.environ["CUTRANS_TEST_MODULES_DIR"] = str(timed)
    prefix = Path(os.environ["CUTRANS_TASK_DIR"]) / "build"
    for suite, steps in (("ui", ("test",)), ("canvas", ("test", "live"))):
        run("zig", "build", "--build-file", HERE / suite / "build.zig", "--prefix", prefix,
            *steps, "-j2", "--summary", "all")
    return {"source": "examples" if collection == packages else str(collection),
            "examples": examples,
            "packages": {p.stem: sha(p) for p in sorted(collection.glob("*.cti"))}}


def replay(exe, runtime):
    run(*PYTHON, HERE / "editing/parity.py", exe, "--runtime", runtime)
    def isolated(suite):
        print(f"Running {suite}.py", flush=True)
        run(*PYTHON, HERE / (suite + ".py"), exe, runtime)

    # Each process has a private temporary profile and separate evidence.
    # Keep the validator busy while the short MCP checks move through two
    # other slots. Desktop, playback and timed input stay outside this pool.
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(isolated, sorted(SUITES, key=lambda name: name != "protocol/validator")))


def factory(exe, runtime, plugins):
    spec = json.loads((ROOT / "plugins/src/ct.pan/plugin.json").read_bytes())
    inspect_package(plugins / "ct.pan.cti", spec, "portable64")
    print("Running", ", ".join(FACTORY), flush=True)
    with ThreadPoolExecutor(len(FACTORY)) as pool:
        list(pool.map(lambda name: run(*PYTHON, HERE / (name + ".py"), exe, runtime, plugins), FACTORY))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--unit", action="store_true", help="Run core, SDK and NanoUI unit tests")
    parser.add_argument("--host", type=Path, help="Use a prebuilt headless host instead of a fresh one")
    parser.add_argument("--desktop", type=Path, help="Also run hidden desktop and attached MCP tests")
    parser.add_argument("--runtime", type=Path, help="Explicit LLVM component for pre-freeze testing")
    parser.add_argument("--plugins", type=Path, help="Test this directory of packaged plugins in --unit")
    parser.add_argument("--services", type=Path, help="Separate service CTIs and index.json for a pre-freeze test")
    args = parser.parse_args()
    if not os.environ.get("CUTRANS_SCRATCH_DIR"):
        parser.error("请通过 tools/dev_task.py run 或 finish 执行")
    scratch = Path(os.environ["CUTRANS_SCRATCH_DIR"]).resolve()
    runtime = (args.runtime or RUNTIME).resolve()
    collection = args.plugins.resolve() if args.plugins else None
    if any(p and p.resolve().is_relative_to(release) for p in (runtime, args.host, args.desktop, collection)):
        verify()
        if collection is None and (release / "Plugins").is_dir():
            collection = release / "Plugins"
    if args.services is not None:
        os.environ["CUTRANS_SERVICES"] = str(args.services.resolve())
    elif collection is not None and (collection / "index.json").is_file():
        os.environ["CUTRANS_SERVICES"] = str(collection)
    require(runtime.is_file(), f"缺少运行组件 {runtime}")
    with tempfile.TemporaryDirectory(dir=scratch) as temp:
        work = Path(temp)
        os.environ.update(TMPDIR=temp + "/", CUTRANS_SCRATCH_DIR=temp, CUTRANS_RUNTIME=str(runtime))
        os.environ.setdefault("CUTRANS_TASK_DIR", str(scratch.parent))
        for kind in ("local", "global"):
            os.environ.setdefault(f"ZIG_{kind.upper()}_CACHE_DIR", str(scratch.parent / "cache" / kind))
        result = {"runtime": sha(runtime)}
        if args.unit:
            result["unit"] = unit(work, runtime, collection)
        if args.host:
            exe = args.host.resolve()
        else:
            exe = work / "cutrans"
            run("zig", "build-exe", "src/host/main.zig", "-lc", *(["-framework","AudioToolbox"] if sys.platform=="darwin" else []), f"-femit-bin={exe}")
        result["host"] = sha(exe)
        replay(exe, runtime)
        result["suites"] = ["editing/parity", *SUITES]
        if collection is not None and (collection / "ct.sound.cti").is_file():
            factory(exe, runtime, collection)
            result["suites"].extend(FACTORY)
        if args.desktop:
            desktop = args.desktop.resolve()
            public_sdk = release / "SDK" if desktop.is_relative_to(release) and exe.is_relative_to(release) else kit
            run(*PYTHON, HERE / "protocol/contracts.py", "--sdk", public_sdk, "--host", exe,
                "--desktop", desktop, "--runtime", runtime)
            run(*PYTHON, HERE / "desktop/check.py", "--exe", desktop, "--host", exe)
            run(*PYTHON, HERE / "desktop/attach.py", "--desktop", desktop, "--host", exe, "--runtime", runtime)
            run(*PYTHON, HERE / "editing/local_gui.py", desktop, exe, runtime)
            run(*PYTHON, HERE / "environment/transfers.py", exe, runtime, desktop)
            result["desktop"] = sha(desktop)
            result["suites"].extend(["protocol/contracts", "desktop/check", "desktop/attach", "editing/local_gui"])
            if collection is not None:
                run(*PYTHON, HERE / "desktop/workspace.py", desktop, exe, runtime, collection)
                result["suites"].append("desktop/workspace")
        save(Path(os.environ["CUTRANS_PROOF_DIR"]) / "executables32.json", result)
        print("Passed", ", ".join(result["suites"]), flush=True)


if __name__ == "__main__":
    main()
