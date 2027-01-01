"""Compare actual Chinese phone sequences on both sides of the G2PW option.

Run inside dev_task, passing --models <ct.speech.models files>. Build only
the frontend in private copies and vary only the session's prepacking flag.
"""
import argparse
import ctypes as ct
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
from statistics import median
import subprocess
import sys
import tempfile
import time


ROOT = Path(__file__).resolve().parents[3]
TEXT = (
    "银行行长行走在长街上。", "这一行字写得很好。", "长江两岸的孩子长大了。",
    "重庆的重量重新计算。", "请把重物放在这里。", "这首音乐让人快乐。",
    "我很乐意去听音乐会。", "他看到门开着。", "今天着急出门着凉了。",
    "妈妈让我把书还给图书馆。", "他还有一些事情没做。", "地方不大却很热闹。",
    "弟弟高兴地笑了。", "姐姐教我学习数学。", "教室里有一张桌子。",
    "我只买了一只小猫。", "他睡得很熟。", "明天你得早点来。",
    "这件事怎么办。", "她把头发扎起来。", "我们现在出发。",
    "这个问题需要处理。", "这条小路到处都是花。", "大家好，欢迎来到海边。",
)
PROBE = r"""
const std = @import("std");
const Frontend = @import("text/root.zig").Frontend;
const heap = std.heap.c_allocator;
export fn openReader(dir: [*:0]const u8) ?*Frontend {
    const t = heap.create(Frontend) catch return null;
    t.* = Frontend.init(heap, std.mem.span(dir)) catch {
        heap.destroy(t);
        return null;
    };
    return t;
}
export fn phones(t: *Frontend, line: [*:0]const u8, out: [*]i64) usize {
    var arena = std.heap.ArenaAllocator.init(heap);
    defer arena.deinit();
    const row = t.phonemes(arena.allocator(), std.mem.span(line), "zh", .{}) catch return 0;
    if (row.phones.len > 4096 or t.zh == null or t.zh.?.session == null) return 0;
    @memcpy(out[0..row.phones.len], row.phones);
    return row.phones.len;
}
export fn closeReader(t: *Frontend) void {
    t.deinit();
    heap.destroy(t);
}
"""


def read(folder):
    lib = ct.CDLL(str(Path.cwd() / "readings.dylib"))
    lib.openReader.argtypes, lib.openReader.restype = [ct.c_char_p], ct.c_void_p
    lib.phones.argtypes, lib.phones.restype = [ct.c_void_p, ct.c_char_p, ct.c_void_p], ct.c_size_t
    lib.closeReader.argtypes, lib.closeReader.restype = [ct.c_void_p], None
    result, elapsed = [], []
    buf = (ct.c_int64 * 4096)()
    obj = lib.openReader(bytes(folder))
    assert obj
    try:
        for line in TEXT:
            start = time.monotonic_ns()
            count = lib.phones(obj, line.encode(), buf)
            elapsed.append(time.monotonic_ns() - start)
            assert count, line
            result.append(buf[:count])
    finally:
        lib.closeReader(obj)
    return dict(ids=result, firstNs=elapsed[0], restNs=elapsed[1:])


def build(folder, packed):
    vendor = ROOT / "vendor/native"
    voice = folder / "voice"
    shutil.copytree(ROOT / "plugins/native/ct.speech/voice", voice)
    (voice / "readings.zig").write_text(PROBE)
    if packed:
        target = voice / "text/frontend/g2pw.zig"
        original = target.read_text()
        flag = '"session.disable_prepacking", "1"'
        assert original.count(flag) == 1
        target.write_text(original.replace(flag, '"session.disable_prepacking", "0"'))
    shutil.copy(ROOT / "plugins/assets/ct.speech.gsv5/libonnxruntime.dylib", folder)
    subprocess.run(["zig", "build-lib", "-dynamic", "-O", "ReleaseFast", "--dep", "ort",
                    "-Mroot=voice/readings.zig", f"-Mort={vendor}/ort/ort.zig",
                    vendor / "jtalk/libctjtalk.a", "-lc", "-lc++", "-framework", "CoreFoundation",
                    "-femit-bin=readings.dylib"], cwd=folder, check=True)


def run(tmp, folder):
    data = {}
    for name in ("packed", "mapped"):
        build(tmp / name, name == "packed")
        data[name] = []
    baseline = None
    for name in ("packed", "mapped", "mapped", "packed"):
        raw = subprocess.check_output([sys.executable, "-B", Path(__file__).resolve(),
                                       "--models", folder.parents[1], "--read"],
                                      cwd=tmp / name, timeout=90)
        row = json.loads(raw)
        ids = row.pop("ids")
        if baseline is None:
            baseline = ids
        for index, line in enumerate(TEXT):
            assert baseline[index] == ids[index], (line, baseline[index], ids[index])
        data[name].append(row)
    symbols = {int(key): value for value, key in (
        row.split("\t") for row in (folder / "symbols.tsv").read_text().splitlines())}
    summary = dict(lines=len(TEXT), phones=sum(map(len, baseline)), identical=True,
                   model=sha256((folder / "g2pW.ort").read_bytes()).hexdigest())
    for name, rows in data.items():
        summary[name] = dict(firstNs=median(r["firstNs"] for r in rows),
                             medianRestNs=median(t for r in rows for t in r["restNs"]))
    report = dict(summary=summary, timings=data, readings={
        key: [symbols[x] for x in ids] for key, ids in zip(TEXT, baseline)})
    path = Path(os.environ["CUTRANS_PROOF_DIR"]) / "g2pw-readings.json"
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False))
    print(summary)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--models", type=Path, required=True)
    parser.add_argument("--read", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    frontend = args.models.resolve() / "speech/Frontend"
    assert (frontend / "g2pW.ort").is_file()
    if args.read:
        print(json.dumps(read(frontend)))
    else:
        with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
            run(Path(tmp), frontend)
