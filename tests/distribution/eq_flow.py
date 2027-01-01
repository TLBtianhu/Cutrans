"""Trace a real EQ edit from an independent author to two pinned environments.

python3 -B tools/dev_task.py run TASK -- python3 -B tests/distribution/eq_flow.py
Requires the signed macOS release. Only the staged user's app may access its
profile. Network access is limited to a single loopback port during downloads.
"""
import argparse
import base64
from contextlib import contextmanager
import json
import math
import os
from pathlib import Path
import re
import runpy
import shutil
import struct
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests/system"), str(ROOT / "tests/isolation"), str(ROOT / "tools")]
import clean
import disk
import freeze
import frozen


EQ = "ct.fx.equalizer"
EDITOR = EQ + ".editor"
REQUESTED = ("ct.mcp", "ct.gui", "ct.wav", EDITOR, "ct.score", "ct.mixer")
FRONTENDS = {"ct.mcp", "ct.gui", "ct.wav", "ct.ui.schema", "ct.ui.canvas", "ct.timeline", EDITOR}
OLD, NEW = "均衡初版", "均衡再版"
RATE, FRAMES = 48000, 24000
ENTRY = "    return ct_sound_equalizer(c, values);"
# 20 log10(0.5) dB. Only adjust the processor's copy, never the composition.
EDIT = """    const call = ct.Call{ .raw = c };
    const trimmed = call.clone(values) orelse return call.fail("EQ clone");
    const db = call.number(values, "output") - 6.020599913279624;
    if (!call.putNumber(trimmed, "output", db)) return call.fail("EQ trim");
    return ct_sound_equalizer(c, trimmed);"""


def read(path):
    return json.loads(path.read_bytes())


def tool(cwd, script, *args):
    subprocess.run([sys.executable, "-B", script, *args], cwd=cwd, env=frozen.author_environment(cwd),
                   check=True, timeout=600)


def artifacts(author):
    result = {}
    for path in sorted((author / "dist").glob("*/*/*.cti")):
        data = read(path)
        name = path.stem
        assert name not in result and json.loads(data["manifest"]) == read(author / "src" / name / "plugin.json")
        code = base64.b64decode(data["bitcode"], validate=True)
        assert freeze.digest(data["manifest"].encode() + b"\0" + code) == data["sha256"]
        result[name] = dict(cti=freeze.sha(path), digest=data["sha256"], bitcode=freeze.digest(code),
                            manifest=freeze.digest(data["manifest"].encode()), target=path.parent.name)
    assert set(result) == {p.parent.name for p in (author / "src").glob("*/plugin.json")}
    return result


def publish(author, repo, packages, first):
    dist = author / "dist"
    before = disk.stamp(dist)
    cli = ROOT / "tools/plugins/publish.py"
    tool(repo.parent, cli, "publish", "--repo", repo, "--dist", dist, "--sdk", author / "SDK",
         "--all" if first else EQ)
    tool(repo.parent, cli, "check", "--repo", repo)
    assert disk.stamp(dist) == before, "发布改写了作者产物"
    index = read(repo / "index.json")
    assert index["serial"] == (1 if first else 2)
    assert {p["name"]: p["digest"] for p in index["packages"]} == {n: a["digest"] for n, a in packages.items()}
    return index


@contextmanager
def serve(repo, work):
    log = work / "http.log"
    with log.open("w") as err, subprocess.Popen(
            [sys.executable, "-B", ROOT / "tools/plugins/publish.py", "serve", "--repo", repo, "--port", "0"],
            cwd=work, stdout=subprocess.PIPE, stderr=err, text=True) as server:
        try:
            url = server.stdout.readline().strip()
            assert re.fullmatch(r"http://127\.0\.0\.1:[1-9][0-9]*", url), (url, log.read_text())
            yield int(url.rsplit(":", 1)[1]), log
        finally:
            server.terminate()
            server.wait(timeout=10)


def requests(log):
    hits = re.findall(r'"GET /(\S+) HTTP/[0-9.]+" (\d+)', log.read_text())
    assert all(status == "200" for _, status in hits), hits
    return [path for path, _ in hits]


def verify_downloads(home, repo, built, paths):
    """Match the request, compressed object, CTI, receipt and content digest."""
    installed = disk.packages(home)
    expected = {"index.json"}
    assert installed.keys() == built.keys()
    for name, versions in built.items():
        expected.add(f"packages/{name}.json")
        releases = read(repo / "packages" / (name + ".json"))["releases"]
        assert len(versions) == len(releases) == len(installed[name]), name
        for artifact, release, receipt in zip(versions, releases, installed[name]):
            assert receipt["release"] == release["release"]
            assert receipt["digest"] == release["digest"] == artifact["digest"]
            file, = release["files"]
            actual, = receipt["files"]
            assert actual["path"] == file["path"] == name + ".cti"
            assert actual["sha256"] == file["sha256"] == artifact["cti"]
            for part in file["parts"]:
                key = part["object"]
                expected.add(f"objects/{key[:2]}/{key}")
    assert expected == set(paths), expected ^ set(paths)
    return installed[EQ]


@contextmanager
def runner(stage, port):
    """Bootstrap through the application's built-in run command, before MCP exists."""
    cmd = clean.command(stage / "Applications" / freeze.app / freeze.headless, stage, port)
    with subprocess.Popen([*cmd, "run", "--isolated"], cwd=stage, env=clean.recipient_env(stage),
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as proc:
        def call(op, **kw):
            print(json.dumps(dict(op=op, args=kw)), file=proc.stdin, flush=True)
            result = json.loads(proc.stdout.readline())
            assert "err" not in result, (op, result)
            return result
        yield call
        proc.stdin.close()
        assert proc.wait(timeout=15) == 0


@contextmanager
def mcp(stage, client, port=None):
    host = stage / "Applications" / freeze.app / freeze.headless
    c = client(host, mode="isolated")
    c.command = [*clean.command(host, stage, port), *c.command[1:]]
    c.env = clean.recipient_env(stage)
    cwd = Path.cwd()
    try:
        os.chdir(stage)
        with c:
            proc = c.process
            yield c.call
        assert proc.returncode == 0
    finally:
        os.chdir(cwd)


def transfer(call, url, plugin=None, **args):
    job = (call("download.start", plugin=plugin, **args) if plugin else
           call("repository.refresh", path=url))
    deadline = time.monotonic() + 60
    while job["status"] == "running":
        if time.monotonic() >= deadline:
            raise TimeoutError(job)
        time.sleep(.02)
        job = call("download.status")
    assert job["status"] == "ready" and job["source"] == url and job["bytes"] == job["total"], job
    return dict(plugin=plugin, installed=job["installed"], bytes=job["bytes"])


def refresh(call, url, expected):
    transfer(call, url)
    listing = call("repository.list")
    assert listing["serial"] == expected["serial"] and listing["source"] == url
    assert listing["packages"] == expected["packages"]


def create(call, name):
    call("env.create", environment=name)
    space = call("open", environment=name)["space"]

    def add(plugin, **values):
        return call("create", space=space, plugin=plugin, values=values)["id"]

    # A single A4 test tone with an active +6 dB band. Fixed object keys let
    # us compare the two compositions byte for byte, apart from package pins.
    sheet = add("ct.score.sheet", notes=[{"$id": "tone", "pitch": 69, "velocity": 80, "duration": 2}])
    voice = add("ct.score", source=sheet, instrument="synth")
    eq = add(EQ, hz4=440, db4=6, output=0)
    mix = add("ct.mixer", tracks=[{"$id": "one", "name": "输入", "source": voice,
                                  "inserts": [{"$id": "fx", "processor": eq}]}])
    assert (sheet, voice, eq, mix) == (1, 2, 3, 4)
    saved = call("env.flush", space=space)
    assert saved["revision"] == saved["savedRevision"] == 4 and not saved["pending"] and not saved["error"]
    return space


def samples(call, space, number, first, count, *, output=None):
    result = call("observe", space=space, id=number, stats=True,
                  request=dict(t=first / RATE, rate=RATE, frames=count))
    assert result["channels"] == 2 and result["revision"] == 4
    if number == 4:
        # The mixer can reuse its prior input on a repeated request.
        assert {3, 4} <= {step["id"] for step in result["stats"]["samples"]}, result["stats"]
    wav = base64.b64decode(result["audio"], validate=True)
    assert wav[:4] == b"RIFF" and wav[8:16] == b"WAVEfmt "
    assert struct.unpack_from("<HHI", wav, 20) == (3, 2, RATE)  # IEEE Float32 stereo
    assert struct.unpack_from("<H", wav, 34) == (32,)
    assert struct.unpack_from("<4sI", wav, 50) == (b"data", count * 8) and len(wav) == 58 + count * 8
    if output:
        output.write_bytes(wav)
    return wav[58:]


def floats(data):
    return struct.unpack(f"<{len(data) // 4}f", data)


def listen(call, space, folder, pins, report, phase, *, output=None):
    state = call("state", space=space)
    saved = disk.read(folder)
    assert all(state[k] == v for k, v in saved.items())
    assert state["packages"] == pins and state["revision"] == 4
    dry = samples(call, space, 2, 0, FRAMES)
    wet = samples(call, space, 4, 0, FRAMES, output=output)
    assert dry != wet
    # Cross a processing block boundary and deliberately ask for the end first.
    split = 12345
    tail = samples(call, space, 4, split, FRAMES - split)
    assert samples(call, space, 4, 0, split) + tail == wet
    row = dict(environment=folder.name, revision=state["revision"], digest=pins[EQ],
               dry=freeze.digest(dry), wet=freeze.digest(wet), reverseSplit=split)
    for key, data in (("dry", dry), ("wet", wet)):
        values = floats(data)
        assert all(map(math.isfinite, values))
        rms = math.sqrt(math.fsum(v * v for v in values) / len(values))
        assert rms > 0
        row[key + "Rms"] = rms
    report["audio"][phase] = row
    return dry, wet


def gui(stage, name, work):
    shot = stage / "eq.png"
    editor = EDITOR + "/main"
    script = f"resize:960x680;click:编辑器;id:menu/inspectors/{editor};live:0.20;"
    exe = stage / "Applications" / freeze.app / freeze.binary
    command = [*clean.command(exe, stage), "--nanoui-dark", "--environment", name, "--id", "3",
               f"--nanoui-snapshot={shot}", f"--nanoui-script={script}"]
    status = json.loads(subprocess.check_output(command, cwd=stage, env=clean.recipient_env(stage), timeout=60))
    assert status["id"] == 3 and status["revision"] == 4 and not status["preview"]
    assert status["editor"] == editor and editor in {item["label"] for item in status["controls"]}
    assert shot.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    target = work / (name + ".png")
    shot.rename(target)
    return dict(editor=editor, environment=name, revision=status["revision"], png=freeze.sha(target))


def record_stage(report, phase, author, repo, home):
    cti, = (author / "dist" / EQ).glob("*/*.cti")
    index = read(repo / "index.json")
    item, = (p for p in index["packages"] if p["name"] == EQ)
    installed = disk.packages(home).get(EQ, [])
    pins = {p.name: disk.read(p)["packages"][EQ] for p in (home / "Environments").iterdir() if p.is_dir()}
    report["stages"][phase] = dict(source=freeze.sha(author / "src" / EQ / "plugin.zig"),
                                  author=read(cti)["sha256"], serial=index["serial"],
                                  published=item["digest"], installed=[r["digest"] for r in installed],
                                  environments=pins)


def edit_and_publish(author, repo, home, first, report):
    """Change one Zig entry point. Check the other two roots after each step."""
    user = disk.stamp(home)
    server = disk.stamp(repo)
    dist = disk.stamp(author / "dist")
    source = author / "src" / EQ / "plugin.zig"
    initial = source.read_text()
    assert initial.count(ENTRY) == 1
    source.write_text(initial.replace(ENTRY, EDIT))
    assert disk.stamp(author / "dist") == dist and disk.stamp(repo) == server and disk.stamp(home) == user
    record_stage(report, "edit", author, repo, home)
    plugin = author / "tools/plugins/plugin.py"
    stale = subprocess.run([sys.executable, "-B", plugin, "check", EQ], cwd=author, capture_output=True,
                           env=frozen.author_environment(author), timeout=60, text=True)
    assert stale.returncode and EQ in stale.stderr and "sources" in stale.stderr, stale.stderr
    # The editor's build record includes the target sources. Recheck its
    # archive after refreshing that record, even though only EQ code changed.
    tool(author, plugin, "build", EQ, EDITOR)
    tool(author, plugin, "check", "--all")
    second = artifacts(author)
    assert disk.stamp(repo) == server and disk.stamp(home) == user
    record_stage(report, "rebuild", author, repo, home)
    assert {k for k in first if first[k] != second[k]} == {EQ}
    for key in ("cti", "digest", "bitcode"):
        assert first[EQ][key] != second[EQ][key], key
    assert first[EQ]["manifest"] == second[EQ]["manifest"]
    index = publish(author, repo, second, False)
    assert disk.stamp(home) == user
    record_stage(report, "publish", author, repo, home)
    after = disk.stamp(repo)
    assert {k for k in server if server[k] != after[k]} == {"index.json", f"packages/{EQ}.json"}
    report["change"] = dict(plugin=EQ, before=ENTRY, after=EDIT, source=freeze.sha(source), staleRejected=True,
                            changedPackages=[EQ], first=first[EQ], second=second[EQ])
    print("旧产物检查已拦截。编辑器归档未变，仅发布均衡器，用户目录未改写", flush=True)
    return second[EQ], index


def exercise(work, stage, author, repo, client, report):
    home = stage / "User"
    old, new = [home / "Environments" / name for name in (OLD, NEW)]
    first = artifacts(author)
    report["initialBuild"] = first
    built = {name: [artifact] for name, artifact in first.items()}
    assert FRONTENDS <= first.keys() and EQ in first
    pins = {n: a["digest"] for n, a in first.items() if n not in FRONTENDS}
    index = publish(author, repo, first, True)
    assert not home.exists()
    with serve(repo, work) as (port, log):
        url = f"http://127.0.0.1:{port}"
        with runner(stage, port) as run:
            assert run("service.list") == {"services": [], "providers": []}
            assert not disk.packages(home) and not clean.native(home)
            refresh(run, url, index)
            report["installs"] = [transfer(run, url, name) for name in REQUESTED]
        initial_gets = requests(log)
        report["firstReceipt"] = verify_downloads(home, repo, built, initial_gets)
        assert sum(item["installed"] for item in report["installs"]) == len(first)
        assert read(home / "Settings/sources.json") == url
        with mcp(stage, client) as call:
            s = create(call, OLD)
            before = listen(call, s, old, pins, report, "first", output=work / (OLD + ".wav"))
        saved = disk.stamp(old)
        installed = disk.stamp(home / "Packages")
        report["gui"] = [gui(stage, OLD, work)]
        assert disk.stamp(old) == saved
        print(f"从空用户经 {url} 下载 {len(first)} 包，已核对请求、收据、初版 PCM 和桌面", flush=True)

        record_stage(report, "baseline", author, repo, home)
        second, next_index = edit_and_publish(author, repo, home, first, report)
        updated = {**pins, EQ: second["digest"]}
        built[EQ].insert(0, second)
        published = disk.stamp(repo)
        with mcp(stage, client, port) as call:
            s = call("open", environment=OLD)["space"]
            refresh(call, url, next_index)
            assert disk.stamp(home / "Packages") == installed and disk.stamp(old) == saved
            record_stage(report, "refresh", author, repo, home)
            assert listen(call, s, old, pins, report, "catalogOnly") == before
            refreshed_gets = requests(log)
            assert refreshed_gets[len(initial_gets):] == ["index.json"]
            report["update"] = transfer(call, url, EQ, digest=second["digest"])
            assert report["update"]["installed"] == 1
            assert listen(call, s, old, pins, report, "oldAfterUpdate") == before
            t = create(call, NEW)
            after = listen(call, t, new, updated, report, "newAfterUpdate", output=work / (NEW + ".wav"))
            assert listen(call, s, old, pins, report, "bothOpen") == before
            rows = [row for row in call("library")["packages"] if row["name"] == EQ]
            assert [(r["release"], r["digest"], r["newest"], r["environments"]) for r in rows] == [
                (2, updated[EQ], True, [NEW]), (1, pins[EQ], False, [OLD])]
        all_gets = requests(log)
        record_stage(report, "update", author, repo, home)
        changes = all_gets[len(refreshed_gets):]
        report["receipts"] = verify_downloads(home, repo, built, all_gets)
        report["releases"] = read(repo / "packages" / (EQ + ".json"))["releases"]
        parts = report["releases"][0]["files"][0]["parts"]
        keys = {part["object"] for part in parts}
        assert {path.split("/")[-1] for path in changes if path.startswith("objects/")} == keys
        assert not keys.intersection(path.split("/")[-1] for path in initial_gets)
        report["http"] = dict(url=url, method="GET", status=200, first=initial_gets,
                              refresh=refreshed_gets[len(initial_gets):], update=changes)
        assert disk.stamp(repo) == published and disk.stamp(old) == saved
        assert installed.items() <= disk.stamp(home / "Packages").items()
        assert disk.files(old / "Compositions") == disk.files(new / "Compositions")
        assert before[0] == after[0]
        expected = struct.pack(f"<{2 * FRAMES}f", *(x / 2 for x in floats(before[1])))
        assert expected == after[1], "再版混音未逐样本减半"
        report["comparison"] = dict(rate=RATE, frames=FRAMES, channels=2, sampleCount=2 * FRAMES,
                                    dryIdentical=True, expectedHalf=freeze.digest(expected),
                                    identicalCompositions=freeze.files(old / "Compositions"),
                                    pinsBefore=pins, pinsAfter=updated)
        print(f"显式更新后新旧环境并存，{2 * FRAMES} 个 Float32 样本逐个减半，合成和原声未变", flush=True)

    # Remove all generated code and downloads from the sandbox, retaining the
    # same two environments, settings, receipts and installed CTIs.
    prior = clean.native(home)
    assert prior and any(name.endswith(".dylib") for name in prior)
    for folder in ("Cache", "Downloads"):
        if (home / folder).exists():
            (home / folder).rename(work / folder)
    assert not clean.native(home)
    for name in ("Packages", "Plugins", "插件仓库", "SDK", "src"):
        assert not (stage / name).exists()
    durable = {p: disk.stamp(home / p) for p in ("Settings", "Packages", "Environments")}
    with mcp(stage, client) as call:
        for path, pinned, reference, phase in ((new, updated, after, "newOffline"), (old, pins, before, "oldOffline")):
            space = call("open", environment=path.name)["space"]
            assert listen(call, space, path, pinned, report, phase) == reference
    report["gui"].append(gui(stage, NEW, work))
    assert all(disk.stamp(home / p) == stamp for p, stamp in durable.items())
    rebuilt = clean.native(home)
    for name, record in prior.items():
        assert rebuilt[name]["text_sha256"] == record["text_sha256"], name
    assert rebuilt.keys() == prior.keys()
    assert requests(log) == all_gets and disk.stamp(repo) == published
    record_stage(report, "offline", author, repo, home)
    report["offline"] = dict(cacheEntriesBefore=len(prior), afterRemoval=0, serverStopped=True,
                             regenerated={k: v["text_sha256"] for k, v in rebuilt.items()})
    print("已关闭 HTTP，移出机器码缓存和下载目录。沙箱内断网重编、双环境重开及桌面复核通过", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", type=Path, default=freeze.release)
    args = parser.parse_args()
    if not __debug__ or not os.getenv("CUTRANS_SCRATCH_DIR") or not os.getenv("CUTRANS_PROOF_DIR"):
        parser.error("请在托管任务内运行并开启 Python 断言")
    base = args.dir.resolve()
    seal = freeze.check_delivery(base)
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        work = Path(tmp).resolve()
        author, stage, repo = work / "author", work / "recipient", work / "source"
        apps = stage / "Applications"
        shutil.copytree(base / freeze.app, apps / freeze.app)
        freeze.check_signatures(apps)
        assert list(apps.iterdir()) == [apps / freeze.app] and list(stage.iterdir()) == [apps]
        assert freeze.files(apps / freeze.app) == seal["app"]
        tool(work, ROOT / "tools/plugins/plugin.py", "export", *REQUESTED, "ct.ui.schema", "ct.ui.canvas",
             "--out", author, "--sdk", base / "SDK")
        sdk = author / "SDK"
        assert freeze.files(sdk) == seal["sdk"]
        source = ROOT / "plugins/src" / EQ / "plugin.zig"
        copy = author / "src" / EQ / "plugin.zig"
        assert not source.samefile(copy) and source.read_bytes() == copy.read_bytes()
        report = {k: seal[k] for k in ("version", "binary", "headless", "compiler", "archive")}
        report.update(source=freeze.sha(source), controls=frozen.controls(work, sdk), stages={}, audio={})
        tool(author, author / "tools/plugins/plugin.py", "build", "--all")
        tool(author, author / "tools/plugins/plugin.py", "check", "--all")
        client = runpy.run_path(str(sdk / "client.py"))["Client"]
        exercise(work, stage, author, repo, client, report)
        assert freeze.sha(source) == report["source"]
        assert list(apps.iterdir()) == [apps / freeze.app] and freeze.files(apps / freeze.app) == seal["app"]
        for name in (OLD, NEW):
            for ext in (".png", ".wav"):
                shutil.copyfile(work / (name + ext), proof / (name + ext))
        freeze.save(proof / "eq-flow.json", report)
        print(proof / "eq-flow.json")


if __name__ == "__main__":
    main()
