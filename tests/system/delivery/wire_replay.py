"""Replay a real build-83 response through the old formatter and a direct writer."""
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from time import perf_counter_ns as clock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from delivery.wire import ROOT, SIZE, Release, dist, png_pixels, read, reference, segmented, session, sha

DRIVER = Path(__file__).with_suffix(".zig")


def measure(tmp, wire, runs):
    rows = {"serialize": [], "direct": []}
    with subprocess.Popen(["./replay"], cwd=tmp, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, bufsize=0) as child:
        try:
            assert child.stderr.readline() == b"READY\n"
            for i in range(runs+1):
                pair = {}
                for op,mode in [(b"S","serialize"),(b"D","direct")][::(-1)**i]:
                    start = clock()
                    child.stdin.write(op)
                    first = child.stdout.read(1)
                    received = clock()
                    assert first == b"{"
                    parts = [first]
                    while not parts[-1].endswith(b"\n"):
                        parts.append(child.stdout.read(65536))
                        assert parts[-1]
                    end = clock()
                    tag,ns = child.stderr.readline().split()
                    assert tag == op and b"".join(parts) == wire
                    pair[mode] = dict(writer_ms=int(ns)/1e6, first_ms=(received-start)/1e6,
                                      read_rest_ms=(end-received)/1e6, read_ms=(end-start)/1e6)
                    if i:
                        rows[mode].append(pair[mode])
            child.stdin.write(b"Q")
            assert child.wait(timeout=5)==0
        except BaseException:
            child.kill()
            print(child.stderr.read()[-600:])
            raise
    rows["paired_difference"] = [{k:a[k]-b[k] for k in a}
                                  for a,b in zip(rows["serialize"],rows["direct"])]
    return {key:dict(rows=values,timing={k:dist([r[k] for r in values]) for k in values[0]})
            for key,values in rows.items()}


def replay(tmp, runs=15):
    subprocess.run(["zig", "build-exe", "-O", "safe", "-lc", DRIVER,
                    f"-femit-bin={tmp / 'replay'}"], check=True)
    capture = tmp/"response.json"
    release = Release(tmp,83)
    images = reference(tmp)
    with session(release,True) as t:
        reply,_ = segmented(t.c,"observe",dict(space=t.space,id=t.targets["filtered"],request=SIZE,
                                                stats=True),capture=capture)
        assert reply["stats"]["renders"] == 2 and reply["stats"]["memoHits"] == 0
    png = base64.b64decode(reply["image"],validate=True)
    assert png_pixels(png,3840,2160) == images["png"]
    assert sha(png) == read(ROOT/".local/task-records/luma83/proof/wire.json")["png_sha256"]
    wire = capture.read_bytes()
    assert wire.endswith(b"\n") and wire.count(b"\n")==1
    timed = measure(tmp,wire,runs)
    return dict(runs=runs,release=release.info,png_sha256=sha(png),wire_sha256=sha(wire),
                wire_bytes=len(wire),measurements=timed,
                sources={str(p.relative_to(ROOT)):sha(p.read_bytes())
                         for p in (DRIVER,Path(__file__),DRIVER.with_name("wire.py"))},
                zig=subprocess.check_output(["zig","version"],text=True).strip(),
                method=[
                    "独立回放。取冻结 83 的 4K Luma 实际 MCP 回包，计时前还原内层 JSON 对象和 Base64 图片。",
                    "serialize 按原 toolResult 路径分块、分配正文并用 std.json.Stringify 写到 16 KiB 缓冲再 flush。",
                    "direct 将预先编码的整包写入同一输出管道。每组预热一次，然后交替先后顺序，逐包比对全部字节。",
                    "writer_ms 为写端墙钟，含背压。first_ms 从发出重放指令到读到第一个字节。read_ms 至收到换行。",
                    "paired_difference 是各相邻组分别相减，含格式化与缓冲写法差异。它与正式 SDK 调用时间独立。",
                ])


if __name__=="__main__":
    if not __debug__:
        raise RuntimeError("需要启用断言")
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as directory:
        os.environ.update(TMPDIR=directory,CLANG_MODULE_CACHE_PATH=directory+"/modules")
        report = replay(Path(directory))
    dest = Path(os.environ["CUTRANS_PROOF_DIR"])/"replay83-current.json"
    dest.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n")
    for key,arm in report["measurements"].items():
        print(key,arm["timing"])
