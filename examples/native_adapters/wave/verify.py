"""Run standalone regression checks and record a compact local benchmark."""
from array import array
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import statistics
import struct
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
RATE, FRAMES = 48000, 192000
FLAGS = ["-std=c11", "-Wall", "-Wextra", "-Werror", "-pedantic", "-O3"]


def test_signal():
    """Four seconds of low-level hiss, stepped noise bursts and isolated clicks."""
    seq = 0x1729
    samples = array("f")
    for index in range(FRAMES):
        burst = RATE <= index < RATE*3//2 or RATE*2 <= index < RATE*11//4
        click = index in (RATE*3, RATE*3+1)
        for c in (0, 1):
            seq = (1664525 * seq + 1013904223) & 0xffffffff
            noise = seq / 2147483648.0 - 1.0
            amplitude = 0.18 if burst and c == int(index >= RATE*2) else 0.001
            samples.append(noise * amplitude + (0.85 if click and c == 0 else 0))
    return samples


def wav(path, samples, fmt=3, bits=32, channels=2, rate=RATE):
    stride = channels * (bits//8)
    meta = struct.pack("<HHIIHH", fmt, channels, rate, rate*stride, stride, bits)
    body = b"WAVEfmt " + struct.pack("<I", 16) + meta + b"JUNK\x03\0\0\0gap\0"
    body += b"data" + struct.pack("<I", len(samples)) + samples
    if len(samples) % 2:
        body += b"\0"
    path.write_bytes(b"RIFF" + struct.pack("<I", len(body)) + body)


def capture(command, log):
    with log.open("wb") as f:
        start = time.perf_counter_ns()
        with subprocess.Popen(command, stdout=f) as proc:
            _, status, usage = os.wait4(proc.pid, 0)
            elapsed = (time.perf_counter_ns()-start) / 1e6
            proc.returncode = os.waitstatus_to_exitcode(status)
            if proc.returncode:
                raise subprocess.CalledProcessError(proc.returncode, command)
    rss = usage.ru_maxrss * (1 if sys.platform == "darwin" else 1024)
    return elapsed, rss


def stats(times):
    return dict(cold_ms=times[0], warm_runs=len(times)-1,
                median_ms=statistics.median(times[1:]),
                p95_ms=sorted(times[1:])[math.ceil((len(times)-1)*.95)-1])


def digest(data):
    return hashlib.sha256(data).hexdigest()


def source_stats():
    names = ["quietspan.h", "quietspan.c", "main.c", "bench.c", "verify.py", "README.md"]
    contents = {name: (HERE/name).read_bytes() for name in names}
    items = {name: dict(lines=len(data.splitlines()), sha256=digest(data))
             for name, data in contents.items()}
    return dict(files=items, total_lines=sum(v["lines"] for v in items.values()),
                sha256=digest(b"".join(k.encode()+b"\0"+v for k, v in contents.items())))


def rms(data):
    return math.sqrt(sum(x*x for x in data) / len(data))


def regression(tmp, cli, src, dst, expected, samples):
    # Bytes are compared after the 58-byte output header.
    for block in (1, 127, 480, 8192, FRAMES):
        subprocess.run([cli, src, dst, "--block", str(block)],
                       check=True, stdout=subprocess.DEVNULL)
        assert dst.read_bytes()[58:] == expected
        dst.unlink()
    out = array("f", expected)
    assert len(out) == 2*FRAMES
    assert all(abs(a) <= abs(b) for a, b in zip(out, samples))

    def attenuation(start, stop, channel):
        region = slice(int(start*RATE)*2 + channel, int(stop*RATE)*2, 2)
        return 20*math.log10(rms(samples[region]) / rms(out[region]))

    closed = attenuation(0.5, 1.0, 0)
    open_quiet_ch = attenuation(1.25, 1.5, 1)
    held = attenuation(1.51, 1.57, 1)
    released = attenuation(3.92, 4.0, 1)
    assert abs(closed - 24) < 0.001 and open_quiet_ch < 0.001
    assert held < 0.001 and released > 23
    for bits in (16, 24, 32):
        sign = 1 << (bits-1)
        values = [-sign, -sign+1, -12, 0, 1, 12, sign-1]
        pcm = b"".join(x.to_bytes(bits//8, "little", signed=True) for x in values)
        mono = tmp / "mono.wav"
        wav(mono, pcm, fmt=1, bits=bits, channels=1, rate=44100)
        subprocess.run([cli, mono, dst, "--range", "0"], check=True, stdout=subprocess.DEVNULL)
        assert dst.read_bytes()[58:] == array("f", (x/sign for x in values)).tobytes()
        dst.unlink()
    invalid = tmp / "invalid.wav"
    invalid.write_bytes(src.read_bytes()[:-13])
    for command in ([cli, invalid, dst], [cli, src, dst, "--ratio", "nan"],
                    [cli, src, dst, "--hold", "-1"], [cli, src, src]):
        assert subprocess.run(command, capture_output=True).returncode != 0
        assert not dst.exists()
    assert src.read_bytes()[-len(expected):] == samples.tobytes()
    return dict(closed_db=closed, quiet_channel_during_burst_db=open_quiet_ch,
                held_db=held, released_db=released)


def verify(tmp):
    assert sys.byteorder == "little"
    cli, bench = tmp/"quietspan", tmp/"bench"
    for target, entry in ((cli, "main.c"), (bench, "bench.c")):
        subprocess.run(["cc", *FLAGS, HERE/"quietspan.c", HERE/entry, "-lm", "-o", target],
                       check=True, cwd=tmp)
    samples = test_signal()
    src, dst, log = tmp/"in.wav", tmp/"out.wav", tmp/"result.txt"
    raw, result = tmp/"input.f32", tmp/"expected.f32"
    raw.write_bytes(samples.tobytes())
    wav(src, samples.tobytes())
    _, kernel_rss = capture([bench, raw, result], log)
    setup, *kernel = map(float, log.read_text().splitlines())
    assert len(kernel) == 102
    expected = result.read_bytes()
    cli_times, peak_rss = [], 0
    for _ in range(42):
        elapsed, rss = capture([cli, src, dst], log)
        cli_times.append(elapsed)
        peak_rss = max(peak_rss, rss)
        assert dst.read_bytes()[58:] == expected
        dst.unlink()
    tests = regression(tmp, cli, src, dst, expected, samples)
    return dict(utc=datetime.now(timezone.utc).isoformat(), platform=platform.platform(),
                compiler=subprocess.check_output(["cc", "--version"], text=True).splitlines()[0],
                flags=FLAGS, frozen=source_stats(), rate=RATE, frames=FRAMES, channels=2,
                input_f32_sha256=digest(raw.read_bytes()), output_f32_sha256=digest(expected),
                kernel={**stats(kernel), "cold_setup_ms": setup, "harness_peak_rss_bytes": kernel_rss},
                cli={**stats(cli_times), "peak_rss_bytes": peak_rss},
                exact_blocks=[1, 127, 480, 1024, 4096, 8192, "varying", FRAMES], attenuation=tests)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as root:
        os.environ["TMPDIR"] = root
        report = verify(Path(root))
    text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    (Path(os.environ["CUTRANS_PROOF_DIR"])/"standalone.json").write_text(text)
    print(text)
