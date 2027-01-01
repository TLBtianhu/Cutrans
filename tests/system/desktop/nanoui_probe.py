"""Positive, offscreen NanoUI regressions. Use only via tools/dev_task.py run."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import statistics
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]
NUI = ROOT / "vendor/nanoui"
PATCH = ROOT / "tools/build/nanoui.patch"
WORK = Path(os.environ["CUTRANS_SCRATCH_DIR"])
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])
PREFIX = WORK.parent / "build"
BIN = PREFIX / "bin"
ZIG = ["zig", "build", "--prefix", str(PREFIX), "-j2"]


def write(file, data):
    (PROOF/file).write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def sha(file):
    return hashlib.sha256(file.read_bytes()).hexdigest()


def run(argv, cwd, **kwargs):
    subprocess.run(argv, cwd=cwd, check=True, timeout=480, **kwargs)


def check_patch():
    """Reconstruct touched files from pristine upstream blobs. Never edit vendor in-place."""
    patch = PATCH.read_text()
    commit = re.search(r"NanoUI ([a-f0-9]{40})", patch)[1]
    names = re.findall(r"^diff --git a/(\S+) b/\1$", patch, re.M)
    if not names or len(names) != len(set(names)):
        raise RuntimeError("incomplete NanoUI patch manifest")

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=NUI, text=True)

    if git("rev-parse", "HEAD").strip() != commit:
        raise RuntimeError("NanoUI checkout differs from the pinned upstream commit")
    changed = set(git("diff", "--name-only", commit, "--", "src").splitlines())
    changed.update(git("ls-files", "--others", "--exclude-standard", "--", "src").splitlines())
    if changed != set(names):
        raise RuntimeError("unaccounted NanoUI sources " + str(changed ^ set(names)))

    with tempfile.TemporaryDirectory(dir=WORK) as folder:
        tree = Path(folder)
        env = dict(os.environ, GIT_CEILING_DIRECTORIES=str(tree.parent))
        originals = set(git("ls-tree", "-r", "--name-only", commit, "--", *names).splitlines())
        for file in sorted(originals):
            target = tree / file
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(subprocess.check_output(["git", "show", commit+":"+file], cwd=NUI))
        for options in (["--check"], []):
            run(["git", "apply", "--whitespace=error", *options, PATCH], tree, env=env)
        for file in names:
            if (tree/file).read_bytes() != (NUI/file).read_bytes():
                raise RuntimeError("patch reconstruction mismatch " + file)
        write("patch.json", dict(commit=commit, patch=sha(PATCH), files={n:sha(tree/n) for n in names}))
        print("Verified", len(names), "patched sources", flush=True)


def build_native(name, extended):
    filters = ["Cutrans"]
    if extended:
        filters.append("a virtualized list builds only the rows in view")
        for unit in ("layout", "motion", "encode_into", "texture", "scroll_api",
                     "texture_affine", "texture_color", "texture_encoding"):
            src = (NUI / ("src/ui/tests_" + unit + ".zig")).read_text()
            filters.extend(re.findall('^test "([^"]+)"', src, re.M))
    run(ZIG + ["test-bin", "-Dllvm=true", "-Doptimize=ReleaseSafe",
               *["-Dtest-filter="+s for s in dict.fromkeys(filters)]], NUI)
    (BIN/"nanoui-tests").replace(BIN/name)


def build_cut():
    # A tiny test root shares production code without importing a desktop entry point.
    with tempfile.TemporaryDirectory(dir=WORK) as folder:
        tree = Path(folder)
        rel = os.path.relpath(ROOT, tree)
        (tree/"build.zig.zon").write_text(
            (ROOT/"tests/system/ui/build.zig.zon").read_text().replace("../../../vendor/nanoui", rel+"/vendor/nanoui"))
        (tree/"build.zig").write_text("""
const std = @import("std");
pub fn build(b: *std.Build) void {
    const target = b.standardTargetOptions(.{});
    const opt = b.standardOptimizeOption(.{});
    const nui = b.dependency("nanoui", .{ .target=target, .optimize=opt, .llvm=true }).module("nanoui");
    const inspector = b.createModule(.{
        .root_source_file = b.path("ROOT/src/ui/panel.zig"), .target=target, .optimize=opt,
        .imports=&.{.{.name="nanoui",.module=nui}},
    });
    const host = b.createModule(.{
        .root_source_file = b.path("ROOT/src/host/session.zig"), .target=target, .optimize=opt,
        .link_libc=true,
    });
    const root = b.createModule(.{
        .root_source_file = b.path("ROOT/src/desktop/text_cut.zig"), .target=target, .optimize=opt,
        .link_libc=true, .imports=&.{
            .{.name="nanoui",.module=nui},.{.name="inspector",.module=inspector},.{.name="session",.module=host},
        },
    });
    if (target.result.os.tag == .macos) root.linkFramework("AudioToolbox", .{});
    const suite = b.addTest(.{.root_module=root,.use_llvm=true,.filters=&.{"CUT input survives"}});
    b.getInstallStep().dependOn(&b.addInstallArtifact(suite, .{.dest_sub_path="test-cut"}).step);
}
""".replace("ROOT", rel))
        run(ZIG+["-Doptimize=ReleaseSafe"], tree)


def build_bench():
    # Keep the upstream scenes, metrics, and renderer. Omit the unrelated Clay dependency.
    source = NUI/"hillclimb"
    with tempfile.TemporaryDirectory(dir=WORK) as folder:
        tree = Path(folder)
        shutil.copytree(source/"src", tree/"src")
        build = (source/"build.zig").read_text()
        build = build.replace('const has_clay = os == .macos or (os == .linux and !target.result.abi.isAndroid());',
                              'const has_clay = false;')
        (tree/"build.zig").write_text(build)
        manifest = (source/"build.zig.zon").read_text().split("        .clay =")[0]
        (tree/"build.zig.zon").write_text(manifest.replace('".."', '"'+os.path.relpath(NUI,tree)+'"')
                                         + '    },\n    .paths = .{""},\n}\n')
        run(ZIG+["-Doptimize=ReleaseFast"], tree)
    run(ZIG+["rows", "-Doptimize=ReleaseFast"], ROOT/"tests/system/ui")


def capture(name, args=(), cwd=WORK):
    result = subprocess.run([BIN/name, *args], cwd=cwd, timeout=90, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True)
    if result.returncode:
        raise RuntimeError((name, result.returncode, result.stdout[-2200:]))
    return result.stdout


def check():
    check_patch()
    expected = {
        "nui-suite": ["a virtualized list builds only the rows in view...OK",
                      "a CVPixelBuffer draws as its bytes do...OK", "own BGRA upload...OK",
                      "taller frame at both ends...OK", "4K uploads return to one warm set",
                      "Cutrans hover easing", "tests passed."],
        "test-cut": ["{ 1, 0, 0, 0 } -> { 1, 0, 0, 0 }", "All 1 tests passed."],
    }
    for name, markers in expected.items():
        body = capture(name)
        (PROOF/(name+".log")).write_text(body)
        if not all(k in body for k in markers) or "SKIP" in body:
            raise RuntimeError((name, body[-1400:]))
        print(name, body.strip().splitlines()[-1], flush=True)
    write("executables.json", {n:sha(BIN/n) for n in expected})


def stress():
    frames = []
    for _ in range(60):
        body = capture("nui-probe")
        rows = [(name, *map(int, values.split())) for name, values in re.findall(
                r"^UPLOAD (\w+) ([0-9 ]+)$", body, re.M)]
        if [r[1] for r in rows] != [0,3,4,1,1,0,3,4,3,0,0] or "SKIP" in body:
            raise RuntimeError(body[-1600:])
        frames.append(rows)
    write("pressure.json", dict(columns=["phase","live","metal","rss","footprint","peak"], frames=frames))
    for i, sample in enumerate(frames[0]):
        print(sample[0], "live", sample[1], "MiB", *(round(statistics.median(r[i][k] for r in frames)/2**20, 3)
                                                     for k in range(2,6)))


def cycling():
    # Repeat the same two orders on one renderer. Extend only the unit test
    # in a throwaway source tree, never the app or the shipping library.
    with tempfile.TemporaryDirectory(dir=WORK) as folder:
        tree = Path(folder)
        for file in ("build.zig", "build.zig.zon"):
            shutil.copyfile(NUI/file, tree/file)
        for directory in ("src", "tools"):
            shutil.copytree(NUI/directory, tree/directory)
        test = tree/"src/ui/tests_encode_into.zig"
        prefix, marker, body = test.read_text().partition('test "Cutrans: 4K uploads')
        if not marker or body.count("for (0..2) |round| {") != 1:
            raise RuntimeError("4K test structure changed")
        test.write_text(prefix+marker+body.replace("for (0..2) |round| {", """for (0..120) |iteration| {
        const round = iteration % 2;
        const cycle = objc.Pool.push();
        defer cycle.pop();"""))
        run(ZIG+["test-bin", "-Dllvm=true", "-Doptimize=ReleaseSafe", "-Dtest-filter=Cutrans: 4K uploads"], tree)
        (BIN/"nanoui-tests").replace(BIN/"nui-cycle")
    result = capture("nui-cycle")
    rows = [(phase, *map(int, fields.split())) for phase, fields in re.findall(
            r"^UPLOAD (\w+) ([0-9 ]+)$", result, re.M)]
    if [r[1] for r in rows] != [0]+[3,4,1,1,0,3,4,3,0,0]*60 or "SKIP" in result:
        raise RuntimeError(result[-1600:])
    write("cycling.json", dict(columns=["phase","live","metal","rss","footprint","peak"], frames=rows))
    retired = [r for r in rows if r[0] == "retired"]
    for period in (retired[:20], retired[-20:]):
        print("retired MiB", *(round(statistics.median(r[k] for r in period)/2**20, 3) for k in range(2,6)))


def benchmark():
    samples = []
    for i in range(4):
        with tempfile.TemporaryDirectory(dir=WORK) as folder:
            capture("hillclimb", ["--only", "nanoui", "--width", "1280", "--height", "800",
                                  "--scale", "2", "--frames", "300", "--repeat", "1",
                                  "--label", "native"], cwd=folder)
            scenes = json.loads((Path(folder)/"history.jsonl").read_text())["results"]
            rows = [json.loads(line) for line in capture("rows", cwd=folder).splitlines()
                    if line.startswith('{"rows":')]
            if len(rows) != 15 or len(scenes) != 7 or any(r["frames"] != 300 for r in scenes):
                raise RuntimeError("incomplete offscreen metrics")
            samples.append(dict(scenes=scenes, rows=rows))
            print("sample", i+1, "complete", flush=True)
    write("performance.json", dict(machine=subprocess.check_output(
        ["sysctl","-n","machdep.cpu.brand_string"], text=True).strip(), samples=samples))


if __name__ == "__main__":
    targets = {
        "patch": check_patch,
        "lines": lambda: run(ZIG+["lines", "-Dllvm=true"], NUI),
        "native": lambda: build_native("nui-probe", False),
        "suite": lambda: build_native("nui-suite", True),
        "cut": build_cut,
        "bench": build_bench,
        "check": check,
        "stress": stress,
        "cycling": cycling,
        "benchmark": benchmark,
    }
    if len(sys.argv) < 2:
        raise SystemExit("Specify one or more of " + ", ".join(targets))
    for target in sys.argv[1:]:
        print(target, flush=True)
        targets[target]()
