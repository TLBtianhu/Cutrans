"""Measure QuietSpan seek recovery using only the public SDK, in a new user home."""
import base64
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time

import integration as it
import verify as v

SECONDS = (0, 4, 12, 32)
BLOCK, STEP, REPEATS = 1024, 65536, 11
MODES = ("seek", "upstream", "continuous", "repeat")
# Prior measurements from the original 0.34 run with the same 36 s input.
OLD_SEEK_MS = {0: 0.058, 4: 4.109, 12: 12.367, 32: 32.783}
# A downstream probe times c->read for an unchanged effect or its input. Its
# response is the normal audio value. No test metadata is added to the PCM.
PROBE = r'''
#include "audio/PCM.h"
#include <stdio.h>
#include <time.h>
static uint64_t ns(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint64_t)t.tv_sec*1000000000 + t.tv_nsec;
}
static CTV read_audio(CT *c, uint64_t source, CTAudioWindow w) {
    CTV req = ct_audio_request(c, w);
    CTV audio = req ? c->read(c, source, req) : NULL;
    CTPCM a;
    return audio && ct_pcm_read(c, audio, w, &a) && a.channels == 2 && !a.latency ? audio : NULL;
}
static int prefix(CT *c, uint64_t source, CTAudioWindow w) {
    for (int64_t i = 0; i < w.first; i += 65536) {
        CTAudioWindow q = {i, w.first-i > 65536 ? 65536 : (uint32_t)(w.first-i), w.rate};
        if (!read_audio(c, source, q)) return 0;
    }
    return 1;
}
CTV ct_render(CT *c, CTV values) {
    CTAudioWindow w;
    if (!ct_audio_window(c, c->request, &w)) return c->fail(c, "bad window");
    uint64_t source = (uint64_t)c->number(c->get(values, "source"));
    int mode = (int)c->number(c->get(values, "mode"));
    /* The caller explicitly disables cross-observation result caching via stats. */
    /* 2 advances the same effect instance before timing the next small block. */
    if (mode == 2 && !prefix(c, source, w)) return c->fail(c, "advance failed");
    uint64_t t = ns();
    CTV audio = read_audio(c, source, w);
    /* 1 matches the effect's current-first source reads and validates each block. */
    if (mode == 1 && !prefix(c, source, w)) return c->fail(c, "source failed");
    uint64_t elapsed = ns()-t;
    if (!audio) return c->fail(c, "sample failed");
    fprintf(stderr, "seek.ns %d %lld %llu\n", mode, (long long)w.first, (unsigned long long)elapsed);
    return audio;
}
'''


def build(tmp):
    probe = tmp/"probe"
    probe.mkdir()
    schema = dict(type="object", fields=dict(
        source=dict(type="ref", format="ct.audio", required=True, locate="identity"),
        mode=dict(type="integer", min=0, max=2)))
    (probe/"plugin.json").write_text(json.dumps(dict(
        abi=46, name="quietspan.seek", title="QuietSpan 取样计时", requires=["ct.media"],
        projection="ct.audio", schema=schema)))
    (probe/"plugin.c").write_text(PROBE)
    packages = {}
    for name, path in [("media", it.SDK/"deps/ct.media"), ("fixture", it.HERE/"checks/fixture"),
                       ("expand", it.HERE), ("seek", probe)]:
        output = tmp/(name+".cti")
        args = [sys.executable, "-B", it.SDK/"pack.py", path, output]
        if name != "media":
            args += ["--lib", it.SDK/"deps/ct.media"]
        subprocess.run(args, check=True)
        packages[name] = it.sha(output)
    subprocess.run(["cc", *v.FLAGS, it.HERE/"main.c", it.HERE/"quietspan.c", "-lm",
                    "-o", tmp/"quietspan"], check=True)
    return packages


def stats(values):
    return dict(p50_ms=statistics.median(values),
                p95_ms=sorted(values)[math.ceil(.95*len(values))-1])


def measure(tmp, raw, output):
    trace = tmp/"cost.txt"
    c = it.metered(tmp/"home", trace)
    observations = []
    try:
        for name in ["media", "fixture", "expand", "seek"]:
            c.call("install", path=str(tmp/(name+".cti")))
        c.call("env.create", environment="Seek")
        s = c.call("open", environment="Seek")["space"]
        asset = c.call("asset.import", space=s, path=str(tmp/"input.bin"))["id"]

        def create(name, **kw):
            return c.call("create", space=s, plugin="quietspan."+name, values=kw)["id"]

        fixture = create("fixture", file=asset)
        fx = create("expand", source=fixture)
        ports = [create("seek", source=fixture if mode == 1 else fx, mode=mode)
                 for mode in range(3)]
        # A host can retain state across separate observations despite zero
        # evaluation memo hits. Each cold read gets its own effect instance.
        cold = {(rep, t): create("seek", source=create("expand", source=fixture), mode=0)
                for rep in range(REPEATS+1) for t in SECONDS}
        it.flush(c, s)
        for rep in range(REPEATS+1):
            for seq in range(len(SECONDS)):
                seconds = SECONDS[(seq+rep) % len(SECONDS)]
                first = seconds * v.RATE
                chunks = math.ceil(first / STEP)
                order = [(leg+rep+seq) % 3 for leg in range(3)] + [3]
                for mode in order:
                    begin = time.perf_counter_ns()
                    result = c.call("observe", space=s, id=cold[rep, seconds] if mode in (0, 3) else ports[mode], stats=True,
                                    request=dict(t=seconds, frames=BLOCK, rate=v.RATE))
                    received = base64.b64decode(result["audio"])[58:]
                    elapsed = (time.perf_counter_ns()-begin)/1e6
                    expected = (raw if mode == 1 else output)[first*8:(first+BLOCK)*8]
                    assert received == expected, (seconds, mode)
                    counters = result["stats"]
                    expected_renders = [3+chunks, 2+chunks, 3+2*chunks, 3][mode]
                    assert counters["renders"] == expected_renders and counters["memoHits"] == 0, counters
                    if mode == 0 and first:
                        assert counters["samples"][1]["request"]["t"] == 0
                    observations.append((rep, mode, seconds, elapsed, expected_renders))
        rss = it.end_meter(c)
    finally:
        c.close()
    times = [list(map(int, line.split()[1:])) for line in trace.read_text().splitlines()
             if line.startswith("seek.ns ")]
    assert len(times) == len(observations)
    buckets = {t:{name:[] for name in MODES} for t in SECONDS}
    for (rep, mode, t, elapsed, renders), (m, frame, ns) in zip(observations, times):
        assert (m, frame) == (0 if mode == 3 else mode, t*v.RATE)
        if rep:
            buckets[t][MODES[mode]].append((ns/1e6, elapsed, renders))
    results = []
    for t, values in buckets.items():
        first = t*v.RATE
        row = dict(distance_seconds=t, history_frames=first,
                   source_reads=1+math.ceil(first/STEP), source_pcm_bytes=(first+BLOCK)*8,
                   output_sha256=v.digest(output[first*8:(first+BLOCK)*8]))
        for mode, samples in values.items():
            raw_ms, mcp_ms, counts = zip(*samples)
            row[mode] = dict(**stats(raw_ms), renders=counts[0], paired_ms=raw_ms)
            if mode in ("seek", "repeat"):
                row[mode+"_mcp"] = stats(mcp_ms)
        row["seek_minus_upstream"] = stats([a[0]-b[0] for a, b in zip(values["seek"], values["upstream"])])
        row["previous_034_cold_ms"] = OLD_SEEK_MS[t]
        row["same_run_seek_divided_by_repeat"] = row["seek"]["p50_ms"]/row["repeat"]["p50_ms"]
        results.append(row)
    return dict(results=results, host_peak_rss_bytes=rss, checked_windows=len(times), different_frames=0)


def dependency_checks(tmp, raw, original):
    """Only the pre-roll changes. The requested input bytes stay identical."""
    offset = 32*v.RATE
    changed = bytearray(raw)
    changed[(offset-12000)*8:offset*8] = raw[v.RATE*8:(v.RATE+12000)*8]
    assert changed[offset*8:(offset+BLOCK)*8] == raw[offset*8:(offset+BLOCK)*8]
    (tmp/"changed.bin").write_bytes(changed)
    v.wav(tmp/"in.wav", changed)
    modified = it.cli(tmp)[2][58:]
    assert modified[offset*8:(offset+BLOCK)*8] != original[offset*8:(offset+BLOCK)*8]
    v.wav(tmp/"in.wav", raw)
    limited = it.cli(tmp, "--range", "12")[2][58:]
    assert limited[offset*8:(offset+BLOCK)*8] != original[offset*8:(offset+BLOCK)*8]
    checks = {}
    home = tmp/"validation"

    def check(label, expected, first=offset, kind="repeat"):
        reply = c.call("observe", space=space, id=effect, stats=True,
                       request=dict(t=first/v.RATE, rate=v.RATE, frames=BLOCK))
        received = base64.b64decode(reply["audio"])[58:]
        assert received == expected[first*8:(first+BLOCK)*8], label
        counters = reply["stats"]
        assert not counters["memoHits"] and not counters.get("truncated")
        reads = [step["request"] for step in counters["samples"] if step["id"] == fixture]
        assert round(reads[0]["t"] * v.RATE) == first and reads[0]["frames"] == BLOCK
        start = round(reads[1]["t"]*v.RATE) if len(reads) > 1 else first
        history = sum(r["frames"] for r in reads[1:])
        assert start+history == first
        # Compare the host's checkpoint evidence with the independently
        # observed source reads and the standalone PCM, including cold seeks.
        points = counters["checkpoints"]
        assert not counters["checkpointsTruncated"]
        assert all(p["id"] == effect and p["key"] == f"quietspan/v1/{v.RATE}/2/{fixture}"
                   for p in points), label
        recovered = [p for p in points if p["op"] == "restore"]
        saved = [p for p in points if p["op"] == "checkpoint"]
        assert recovered and all(p["at"] == str(first) for p in recovered)
        assert all(p["status"] == "invalid" and p["reason"] == "dependencyMismatch"
                   and int(p["position"]) <= first and p["bytes"] > 0 for p in recovered[:-1])
        last = recovered[-1]
        if start:
            assert last["status"] == "hit" and last["position"] == str(start) and last["bytes"] > 0, label
        elif label.startswith("ephemeral_"):
            assert last["status"] == "skipped" and last["reason"] == "ephemeral", label
        else:
            assert last["status"] == "miss" and last["reason"] == ("allInvalid" if len(recovered)>1 else "notFound"), label
        assert saved[-1]["at"] == str(first + BLOCK)
        assert all(p["position"] == p["at"] and p["bytes"] > 0 for p in saved)
        if label.startswith("ephemeral_"):
            assert all(p["status"] == "skipped" and p["reason"] == "ephemeral" for p in saved)
        else:
            assert all(p["status"] == "staged" for p in saved)
        if kind == "cold":
            assert start == 0, (label, start)
        if kind == "repeat":
            assert history == 0, (label, history)
        if kind == "partial":
            assert 0 < start < first, (label, start, first)
        checks[label] = dict(first=first, restored_or_start=start, replay_frames=history,
                             source_reads=len(reads), different_frames=0, output_sha256=v.digest(received),
                             restore=last, invalidated=len(recovered)-1,
                             staged=sum(p["status"] == "staged" for p in saved), last_offer=saved[-1])

    def patch(target, path, value):
        rev = c.call("read", space=space, id=target)["revision"]
        c.call("patch", space=space, id=target, revision=rev,
               patches=[dict(op="replace", path=path, value=value)])

    with it.open_client(home) as c:
        for name in ["media", "fixture", "expand"]:
            c.call("install", path=str(tmp/(name+".cti")))
        c.call("env.create", environment="Validation")
        space = c.call("open", environment="Validation")["space"]
        a, b = [c.call("asset.import", space=space, path=str(tmp/name))["id"]
                for name in ["input.bin", "changed.bin"]]
        fixture = c.call("create", space=space, plugin="quietspan.fixture", values={"file":a})["id"]
        effect = c.call("create", space=space, plugin="quietspan.expand", values={"source":fixture})["id"]
        other = c.call("create", space=space, plugin="quietspan.expand", values={"source":fixture})["id"]
        main_effect = effect
        effect = create_sequential = c.call("create", space=space, plugin="quietspan.expand",
                                            values={"source":fixture})["id"]
        total, step = len(raw)//8, 16384
        for first in range(0, total, step):
            frames = min(step, total-first)
            reply = c.call("observe", space=space, id=create_sequential, stats=True,
                           request=dict(t=first/v.RATE, rate=v.RATE, frames=frames))
            assert reply["stats"]["renders"] == 2 and not reply["stats"]["memoHits"]
            events = reply["stats"]["checkpoints"]
            assert [p["status"] for p in events] == (["hit","staged"] if first else ["staged"])
            if first:
                assert events[0]["position"] == str(first)
            assert events[-1]["position"] == str(first + frames)
            assert base64.b64decode(reply["audio"])[58:] == original[first*8:(first+frames)*8]
        checks["sequential"] = dict(frames=total, blocks=math.ceil(total/step),
                                    history_replays=0, different_frames=0)
        check("sequential_then_backward", original, first=35*v.RATE, kind="partial")
        effect = main_effect
        check("first_jump", original, kind="cold")
        check("repeated_jump", original)
        check("forward", original, offset+v.RATE, kind="partial")
        check("backward", original, offset-v.RATE//2, kind="partial")
        patch(other, "/threshold", -41)
        check("unrelated_edit", original)
        effect = create_sequential
        check("before_contiguous_source_edit", original, kind="either")
        patch(fixture, "/file", b)
        check("contiguous_source_edit", modified, first=offset+BLOCK, kind="cold")
        effect = main_effect
        check("history_changed", modified, kind="cold")
        check("history_changed_repeat", modified)
        patch(fixture, "/file", a)
        check("history_reverted", original, kind="either")
        patch(effect, "/range", 12)
        check("effect_changed", limited, kind="cold")
        check("effect_changed_repeat", limited)
        patch(fixture, "/transient", True)
        check("ephemeral_first", limited, kind="cold")
        check("ephemeral_second", limited, kind="cold")
        patch(fixture, "/transient", False)
        check("trackable_again", limited, kind="either")
        check("trackable_again_repeat", limited)
        it.flush(c, space)
        c.call("close", space=space)
    with it.open_client(home) as c:
        space = c.call("open", environment="Validation")["space"]
        check("process_restarted", limited, kind="cold")
        check("process_restarted_repeat", limited)
        c.call("close", space=space)
    return checks


def run(tmp):
    assert v.source_stats()["sha256"] == it.BASE
    packages = build(tmp)
    original = v.test_signal().tobytes()
    raw = original * (max(SECONDS)//4 + 1)
    (tmp/"input.bin").write_bytes(raw)
    v.wav(tmp/"in.wav", raw)
    _, _, reference = it.cli(tmp)
    output = reference[58:]
    assert len(raw) == len(output) and v.digest(output[:len(original)]) == it.EXPECTED
    started = datetime.now(timezone.utc).isoformat()
    return dict(started=started, abi=46, host=it.sha(it.HOST),
                desktop=it.sha(it.DESKTOP) if it.DESKTOP.is_file() else None,
                baseline_sha256=it.BASE,
                script_sha256=it.sha(Path(__file__)), packages=packages,
                input_sha256=v.digest(raw), reference_sha256=v.digest(output),
                source_seconds=len(raw)//(8*v.RATE), block_frames=BLOCK, rate=v.RATE, channels=2,
                warmup=1, runs=REPEATS, methods=[
                    "固定 1024 帧。36 秒输入由先前的四秒合成噪声重复九次，原命令行连续处理整段，仅初始化一次。各起点的输入窗口完全相同。",
                    "全新隔离用户。SDK 接收者围绕 c->read 和 PCM 校验计时，按轮次交替顺序。每种距离和路径预热一次，后续 11 次计入统计，p95 取上整秩。",
                    "seek 每次新建独立效果实例，确认历史首块来自零秒，读取指定窗口，计入当前输入、全部预卷和效果计算。seek_mcp 另含外层观察、传输和解码。",
                    "repeat 复用相同合成，在前一次冷跳之后重新请求相同位置，统计模式跳过投影结果缓存。必须读到本次输入且不补算前缀。",
                    "previous_034_cold_ms 是同一作者在构建 83 测得的冷跳中位数。本次比较优先看同一试验内的冷跳与重复跳。",
                    "upstream 直接读取同一来源，按相同顺序先取目标窗口、再按 65536 帧读取所有历史，包含素材读取、拷贝和有限值校验。只测内存中的测试素材，不代表媒体解码。",
                    "seek_minus_upstream 按轮相减估计包含滤波与适配的额外耗时，不能当作单一内核的精确计时。",
                    "continuous 在同一次求值中先连续处理前缀，计时只计随后 1024 帧。通过实际渲染次数确认无额外历史补算，所有路径均要求零缓存命中。"
                ], **measure(tmp, raw, output), validation=dependency_checks(tmp, raw, output))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as folder:
        os.environ["TMPDIR"] = folder
        os.chdir(folder)
        try:
            report = run(Path(folder))
        finally:
            os.chdir(it.HERE)
    destination = "seek.preview.json" if "WAVE_HOST" in os.environ else "seek.json"
    (it.PROOF/destination).write_text(json.dumps(report, ensure_ascii=False, indent=2)+"\n")
    for row in report["results"]:
        for key in MODES:
            row[key].pop("paired_ms")
    print(json.dumps(report, ensure_ascii=False, indent=2))
