"""Compare the 20 boundaries of the delivered work against independent FFmpeg decoding.

Run in a managed task. Pass a prior decoded-cuts.json with --reference to also
require identical full-size RGBA. No images or audio are kept in this report.
"""
import argparse
import base64
from fractions import Fraction
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "tests/system")]
import disk
import freeze
from frontends.install import native
from works.work_grid import FPS, SOURCE, TITLE, read

FFMPEG = ["ffmpeg", "-nostdin", "-v", "error", "-threads", "2"]
Y_OUT = ["-fps_mode", "passthrough", "-pix_fmt", "gray", "-f", "rawvideo", "pipe:1"]
TV = "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,extractplanes=y"


def decode(folder):
    table = read(folder / "environment.json")
    info = read(folder / "Compositions/8.cut")
    assert info["plugin"] == "ct.decode.video" and info["values"]["offset"] == 0
    source = table["assets"][str(info["values"]["asset"])]
    movie = folder / source["file"]
    assert freeze.sha(movie) == source["sha256"]
    tracks = read(folder / "Compositions/1.cut")["values"]["tracks"]
    picture, = [row for row in tracks if row["$id"] == "picture"]
    clips = picture["clips"]
    assert len(clips) == 21
    frames = []
    for left, right in zip(clips, clips[1:]):
        cut = round(right["start"] * FPS)
        assert cut / FPS == right["start"] == left["start"] + left["duration"]
        for number, clip in ((cut - 1, left), (cut, right)):
            assert clip["source"] == 8 and clip["in"] == clip["start"] and clip["speed"] == 1
            frames.append(number)

    fields = "codec_name,width,height,pix_fmt,color_range,color_space,r_frame_rate,time_base,start_time,duration,nb_frames"
    cmd = ["ffprobe", "-v", "error", "-threads", "2", "-select_streams", "v",
           "-show_entries", "stream=" + fields + ":frame=pts", "-of", "json", movie]
    stream = json.loads(subprocess.check_output(cmd, timeout=90))
    video, = stream["streams"]
    assert video["color_range"] == "tv" and video["color_space"] == "bt709"
    assert Fraction(video["r_frame_rate"]) == FPS and int(video["nb_frames"]) == 4550
    pts = [row["pts"] for row in stream["frames"]]
    step = Fraction(1, FPS) / Fraction(video["time_base"])
    assert step.denominator == 1 and pts == list(range(0, int(step)*4550, int(step)))
    select = "+".join(f"eq(n\\,{i})" for i in frames)
    area = video["width"] * video["height"]
    assert len(frames) == len(set(frames)) == 40 and frames == sorted(frames)
    raw = subprocess.check_output([*FFMPEG, "-i", movie, "-an", "-vf", f"select={select},extractplanes=y",
                                   *Y_OUT], timeout=90)
    assert len(raw) == area * len(frames)
    planes = {n: raw[i*area:(i+1)*area] for i, n in enumerate(frames)}
    return planes, dict(source=source["sha256"], stream=video, frames=frames,
                        timestamps=dict(count=len(pts), first=pts[0], last=pts[-1], step=int(step)),
                        sha256Y={str(n): freeze.digest(y) for n, y in planes.items()})


def check(bundle, work, reference):
    seal = freeze.check_delivery(freeze.release)
    planes, details = decode(bundle / "Environments" / TITLE)
    frames = details["frames"]
    width, height = (details["stream"][k] for k in ("width", "height"))
    host = freeze.release / freeze.app / freeze.headless
    env = {k: v for k, v in os.environ.items() if not k.startswith("CUTRANS_")}
    env.update(HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/", CUTRANS_HOME=str(work / "home"))
    records = []
    with native(host, env) as call:
        assert not call("plugins")["plugins"]
        call("env.import", environment=TITLE, path=str(bundle))
        space = call("open", environment=TITLE)["space"]
        for i, n in enumerate(frames):
            reply = call("observe", space=space, id=1, request=dict(t=n/FPS, width=width, height=height, signal="image"),
                         delivery=dict(encoding="rgba"))
            raw = base64.b64decode(reply["rgba"], validate=True)
            assert len(raw) == width * height * 4
            if reply.get("frame"):
                assert call("frame.release", space=space, frame=reply["frame"])["released"]
            y = subprocess.check_output([*FFMPEG, "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{width}x{height}",
                                         "-i", "pipe:0", "-vf", TV, *Y_OUT], input=raw, timeout=20)
            assert len(y) == len(planes[n])

            def distance(frame):
                return sum(abs(a-b) for a, b in zip(planes[frame], y)) / len(y)

            other = frames[i ^ 1]
            records.append(dict(frame=n, adjacent=other, mae=distance(n), adjacentMae=distance(other),
                                sha256RGBA=freeze.digest(raw)))
        assert call("env.status", space=space)["revision"] == 18
    errors = [r["mae"] for r in records]
    unresolved = [r["frame"] for r in records if r["mae"] == r["adjacentMae"]]
    opposite = [r["frame"] for r in records if r["mae"] > r["adjacentMae"]]
    version = subprocess.check_output(["ffmpeg", "-version"], text=True).splitlines()[0]
    result = dict(version=seal["version"], host=seal["headless"], sdk=seal["archive"], decoder=version,
                  reference=details, outputFilter=TV, frames=records, unresolved=unresolved, opposite=opposite,
                  closest=len(records)-len(unresolved)-len(opposite), medianMae=statistics.median(errors), maxMae=max(errors))
    if reference:
        previous = read(reference)
        assert previous["reference"] == details
        different = [r["frame"] for r, prior in zip(records, previous["frames"])
                     if (r["frame"], r["sha256RGBA"]) != (prior["frame"], prior["sha256RGBA"])]
        assert len(records) == len(previous["frames"])
        result.update(baseline=freeze.sha(reference), unchangedRGBA=len(records)-len(different), different=different)
    return result


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("请保留 Python 断言")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, default=SOURCE)
    parser.add_argument("--reference", type=Path)
    args = parser.parse_args()
    bundle = args.bundle.resolve(strict=True)
    before = disk.stamp(bundle)
    try:
        with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
            report = check(bundle, Path(tmp), args.reference)
    finally:
        assert disk.stamp(bundle) == before
    freeze.save(Path(os.environ["CUTRANS_PROOF_DIR"]) / "decoded-cuts.json", report)
    assert report["closest"] == 40 and not report.get("different")
    print("原片与切点对应", report["closest"], "平均绝对差中位数", report["medianMae"])
