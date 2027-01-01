"""Observe a delivered production in a fresh account with the frozen SDK.

Supply the production's reference JSON. Keep only sample hashes and timing data.
The test never opens the original folder for writing, touches accounts outside
the managed workspace or converts historical product formats.
"""
import argparse
import base64
import hashlib
import json
import math
import os
from pathlib import Path
import statistics
import struct
import sys
import tempfile
import time
import zlib


def load(path):
    return json.loads(path.read_bytes())


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def fingerprint(folder):
    files = {}
    for file in folder.rglob("*"):
        if file.is_file() and file.name != ".DS_Store":
            hash_value = hashlib.sha256()
            with file.open("rb") as stream:
                while chunk := stream.read(1024 * 1024):
                    hash_value.update(chunk)
            files[file.relative_to(folder).as_posix()] = hash_value.hexdigest()
    return files


def require(value, message):
    if not value:
        raise RuntimeError(message)


def pixel_hash(data, request):
    """Compare exactly delivered RGBA pixels independent of IDAT compression."""
    require(data.startswith(b"\x89PNG\r\n\x1a\n"), "不是 PNG")
    compressed = bytearray()
    pos = 8
    header = None
    while True:
        length, tag = struct.unpack_from(">I4s", data, pos)
        end = pos + 8 + length
        body = data[pos+8:end]
        require(end + 4 <= len(data) and zlib.crc32(data[pos+4:end]) == struct.unpack_from(">I", data, end)[0],
                f"无法校验 PNG {tag!r}")
        if pos == 8:
            width, height = request["width"], request["height"]
            require(tag == b"IHDR" and body == struct.pack(">II5B", width, height, 8, 6, 0, 0, 0),
                    "PNG 不是请求大小的无交错 RGBA8")
            header = body
        elif tag == b"IDAT":
            compressed.extend(body)
        elif tag == b"IEND":
            require(not body and end+4 == len(data), "PNG 末尾不完整或有多余数据")
            break
        else:
            require(tag[0] & 32, f"意外的 PNG 必需块 {tag!r}")
        pos = end + 4
    stride = width * 4 + 1
    stream = zlib.decompressobj()
    rows = stream.decompress(compressed, stride * height + 1)
    require(stream.eof and not stream.unused_data and len(rows) == stride * height,
            "PNG 像素数据长度错误")
    require(not any(rows[::stride]), "观察编码器的 PNG 行滤波方式变化，需更新取样解码")
    pixels = hashlib.sha256(header)
    rows = memoryview(rows)
    for pos in range(0, len(rows), stride):
        pixels.update(rows[pos+1:pos+stride])
    return pixels.hexdigest()


def observation_hash(result, number, t):
    signals = {}
    if "image" in result:
        signals["image"] = pixel_hash(base64.b64decode(result["image"], validate=True), result["request"])
    if "audio" in result:
        signals["audio"] = digest(base64.b64decode(result["audio"], validate=True))
    require(signals, f"合成 {number} 在 {t} 没有音画")
    return signals


def observe(c, space, number, t, settings, **options):
    result = c.call("observe", space=space, id=int(number), request=dict(settings, t=t), **options)
    return observation_hash(result, number, t)


def cache_trials(Client, host, source, reference, proof, scratch):
    """ABBA in new processes. The timer includes MCP transport but excludes validation."""
    names = {"1": "全片", "8": "解码画面", "4": "均衡", "5": "混音"}
    trials = []
    comparisons = 0
    for enabled in (0, 1, 1, 0):
        readings = {}
        with tempfile.TemporaryDirectory(dir=scratch) as tmp:
            from client import install_services
            c = Client(host, home=Path(tmp) / "profile", mode="isolated")
            c.env.update(HOME=tmp, CFFIXED_USER_HOME=tmp, TMPDIR=tmp+"/",
                         CUTRANS_PROJECTION_CACHE=str(enabled), CUTRANS_PROJECTION_STATS="1")
            c.env.pop("CUTRANS_RUNTIME", None)
            install_services(host, Path(tmp) / "profile", host.parents[3] / "Plugins", env=c.env,
                             services=["mcp", "encode.png", "encode.wav"])
            with c:
                c.call("env.import", environment="隔离试验", path=str(source))
                space = c.call("open", environment="隔离试验")["space"]
                for number, label in names.items():
                    entries = reference["samples"][number]
                    results = readings[label] = {}
                    for name, rows in (("warmup", entries[:1]), ("first", entries[1:9]),
                                       ("repeat", entries[1:9]*3)):
                        durations = []
                        for row in rows:
                            request = dict(reference["settings"], t=row["t"])
                            start = time.monotonic_ns()
                            reply = c.call("observe", space=space, id=int(number), request=request)
                            durations.append((time.monotonic_ns()-start)/1e6)
                            actual = dict(t=row["t"], **observation_hash(reply, number, row["t"]))
                            require(row == actual, f"{label} 在 {row['t']} 秒与基准不同")
                            comparisons += 1
                        results[name] = dict(n=len(rows), total=sum(durations), p50=statistics.median(durations),
                                             p95=sorted(durations)[math.ceil(.95*len(durations))-1])
            trials.append(dict(enabled=enabled, measurements=readings))
    result = {}
    for label in names.values():
        off, on = (statistics.median(t["measurements"][label]["repeat"]["p50"]
                                    for t in trials if t["enabled"] == flag) for flag in (0, 1))
        result[label] = dict(withCache=on, withoutCache=off, speedup=off/on)
    report = dict(host=digest(host.read_bytes()), checks=comparisons, measurements=trials,
                  units="wall ms, MCP including encoding, excluding digest and assertions",
                  settings=reference["settings"], medianOfRepeatP50=result)
    (proof / "projection-cache.json").write_text(json.dumps(report, ensure_ascii=False, indent=2)+"\n")
    print(comparisons, "次开关缓存交叉取样", result)


def sample(c, space, reference, report):
    rows = [(number, row) for number in report["keys"] for row in reference["samples"][number]]
    for name, batch in (("initial", rows), ("repeat", rows), ("reverse", rows[::-1])):
        durations = []
        for number, row in batch:
            start = time.monotonic_ns()
            actual = dict(t=row["t"], **observe(c, space, number, row["t"], report["settings"]))
            durations.append((time.monotonic_ns()-start)/1e6)
            report["totalCalls"] += 1
            if name == "initial":
                report["samples"].setdefault(number, []).append(actual)
            if row != actual:
                report["different"].append(dict(route=name, id=number, actual=actual, expected=row))
        report["elapsedMs"].append(dict(route=name, total=sum(durations), p50=statistics.median(durations),
                                        p95=sorted(durations)[math.ceil(.95*len(durations))-1]))
    report["checked"] = len(rows)


def mutations(c, space, settings):
    """Change one active audio source, one active clip, and a separate mix."""
    def full(t=36, **kwargs):
        return observe(c, space, 1, t, settings, **kwargs)

    initial = full()
    earlier = full(12.25)
    revision = c.call("state", space=space)["revision"]
    for signal in ("audio", "image"):
        separate = observe(c, space, 1, 36, dict(settings, signal=signal))
        require(separate == {signal: initial[signal]}, f"{signal} 单取和联合输出不同")
    require(full(stats=True) == initial, "带统计的冷算与热结果不同")
    result = dict(t=36, initial=initial, originalRevision=revision, splitMatches=True, withStatsMatches=True)
    for number, path, value, name, changed in (
        (4, "/highDb", -9, "changedSource", {"audio"}),
        (1, "/tracks/@picture/clips/@c05_f0708/opacity", .27, "changedClip", {"image"}),
        (12, "/masterDb", -18, "unrelated", set()),
    ):
        current = c.call("read", space=space, id=number)
        c.call("patch", space=space, id=number, revision=current["revision"],
               patches=[dict(op="replace", path=path, value=value)])
        after = full()
        require({signal for signal in initial if initial[signal] != after[signal]} == changed,
                f"修改 {number} 的 {path} 后失效范围不符")
        require(full(stats=True) == after, f"{name} 命中与冷算不一致")
        result[name] = after
        if name == "changedClip":
            require(earlier == full(12.25), "编辑另一段画面时早先镜头改变")
        c.call("undo", space=space)
        require(full() == initial, f"{name} 撤销后内容未恢复")
    result.update(undoVerified=True, earlierClipPreserved=True,
                  finalTestRevision=c.call("env.flush", space=space)["savedRevision"])
    require(result["finalTestRevision"] == revision + 6, "修改和撤销的保存修订数不符")
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--release", required=True, type=Path)
    p.add_argument("--environment", required=True, type=Path)
    p.add_argument("--reference", required=True, type=Path)
    p.add_argument("--edits", action="store_true", help="另测《急性恋愛中毒》的三处修改与撤销")
    p.add_argument("--cache", action="store_true", help="另测《急性恋愛中毒》的共享缓存关开开关对照")
    args = p.parse_args()
    release = args.release.resolve()
    sdk = release / "SDK"
    sys.path.insert(0, str(sdk))
    from client import Client, install_services
    source = args.environment.resolve()
    require((source / "root.json").is_file() and load(source / "root.json").get("format") == "cutrans.root/1",
            "交付目录须带 root.json，否则导入器会把它当成单份环境")
    before = fingerprint(source)
    table, = (source / "Environments").glob("*/environment.json")
    environment_hash = digest(table.read_bytes())
    env = load(table)
    require(env["format"] == "cutrans.environment/1", "需要当前磁盘环境格式")
    reference = load(args.reference)
    require(reference["compositionHash"] == env["compositions"] and reference["assetHash"] == env["assets"],
            "原作的合成或素材摘要与历史基准不符")
    root = table.parent.relative_to(source).as_posix()
    for number, expected in env["compositions"].items():
        require(before[f"{root}/Compositions/{number}.cut"] == expected, f"合成 {number} 文件变化")
    for number, asset in env["assets"].items():
        require(before[f"{root}/{asset['file']}"] == asset["sha256"], f"素材 {number} 文件变化")
    require(int(table.with_name("next").read_bytes()) == reference["next"], "发号记录变化")
    require(set(reference["samples"]) == set(env["compositions"]), "基准未覆盖每份合成")
    times = reference["times"]
    require(times and len(set(times)) == len(times), "基准时刻为空或重复")
    for number, rows in reference["samples"].items():
        require([row["t"] for row in rows] == times, f"合成 {number} 未覆盖全部基准时刻")
    require(set(env["plugins"]) == {p.name for p in (source / "Packages").iterdir()}, "依赖未精确闭合")
    factory = load(release / "Plugins/index.json")
    targets = {}
    for name, pinned in env["plugins"].items():
        file, = (source / "Packages" / name).glob("*/*.cti")
        require(file.read_bytes() == (release / "Plugins" / file.name).read_bytes(), f"{name} 与出厂包不同")
        manifest = json.loads(load(file)["manifest"])
        require(type(manifest["abi"]) is int and manifest["abi"] == 46, f"{name} 的 ABI 不符")
        require(digest(file.read_bytes()) == factory[name]["sha256"], f"{name} 与出厂索引摘要不符")
        targets[name] = factory[name]["target"]
        require(load(file.with_name("package.json"))["digest"] == pinned, f"{name} 引用摘要不符")
    frozen = load(release / "frozen.json")
    require(digest((sdk / "client.py").read_bytes()) == frozen["sdk"]["client.py"], "客户端与冻结记录不符")
    bundle, = release.glob("Cutrans *.app")
    host = bundle / "Contents/MacOS/cutrans-headless"
    require(frozen["headless"] == digest(host.read_bytes()), "宿主与冻结记录不符")
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    scratch = Path(os.environ["CUTRANS_SCRATCH_DIR"])
    report = dict(version=frozen["version"], archive=frozen["archive"], host=frozen["headless"],
                  desktop=frozen["binary"], environment=environment_hash, original=reference["environment"],
                  baselineHost=reference["host"], baselineReport=digest(args.reference.read_bytes()),
                  imageHash="sha256(IHDR body + unfiltered RGBA8 pixels)", audioHash="sha256(WAV)",
                  revision=env["revision"], next=int(table.with_name("next").read_bytes()),
                  assetHash=env["assets"], compositionHash=env["compositions"], settings=reference["settings"],
                  keys=list(env["compositions"]), times=reference["times"], samples={}, different=[],
                  targets=targets, totalCalls=0, elapsedMs=[])
    with tempfile.TemporaryDirectory(dir=scratch) as tmp:
        home = Path(tmp) / "profile"
        c = Client(host, home=home, mode="isolated")
        c.env.update(HOME=tmp, CFFIXED_USER_HOME=tmp, TMPDIR=tmp+"/")
        c.env.pop("CUTRANS_RUNTIME", None)
        report["externalServices"] = install_services(host, home, release / "Plugins", env=c.env,
                                                       services=["mcp", "encode.png", "encode.wav"])
        with c:
            require({p["name"] for p in c.call("plugins")["plugins"]} == set(report["externalServices"]),
                    "导入前只能有操作和编码服务")
            c.call("env.import", environment="实片复测", path=str(source))
            space = c.call("open", environment="实片复测")["space"]
            state = c.call("state", space=space)
            require(state["format"] == "cutrans/46", "导入未产生当前版本的内存快照")
            require(state["packages"] == env["plugins"] and not set(state["packages"]).intersection(report["externalServices"]),
                    "操作入口或编码器不应成为作品依赖")
            require(state["revision"] == report["revision"], "导入修订变化")
            imported = fingerprint(home / "Environments/实片复测")
            original = {name[len(root)+1:]: value for name, value in before.items() if name.startswith(root + "/")}
            changed = sorted(k for k in imported.keys() | original.keys() if imported.get(k) != original.get(k))
            require(not changed, f"空用户导入后，文件发生变化 {changed}")
            report["importByteIdentical"] = True
            sample(c, space, reference, report)
            if args.edits:
                report["mutations"] = mutations(c, space, report["settings"])
                if "mutations" in reference:
                    report["mutationsMatch"] = report["mutations"] == reference["mutations"]
    report["originalUnchanged"] = fingerprint(source) == before
    (proof / "sample-comparison.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    print("作品核对", report["checked"], "采样点", report["totalCalls"], "次调用", len(report["different"]), "处差异")
    require(report["originalUnchanged"] and not report["different"], "作品副本或结果变化")
    require(report.get("mutationsMatch", True), "编辑或撤销结果与基准不符")
    if args.cache:
        cache_trials(Client, host, source, reference, proof, scratch)
        require(fingerprint(source) == before, "缓存试验影响了交付原件")


if __name__ == "__main__":
    main()
