"""Read movies forward, backward and at random with a kept decoder, byte for byte."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "sdk"))
from client import Client

# Long key frame intervals with B frames are what makes a lone frame slow.
SOURCE = ["-f", "lavfi", "-i", "testsrc2=size=320x180:rate={rate}:duration=4"]
X264 = ["-c:v", "libx264", "-g", "250", "-bf", "3", "-pix_fmt", "yuv420p"]
CASES = {
    "b-frames": ("24", X264), "ntsc": ("30000/1001", X264), "all-intra": ("25", ["-c:v", "prores_ks", "-profile:v", "1"]),
    "bt709": ("24", [*X264, "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709"]),
    "hevc": ("24", ["-c:v", "libx265", "-tag:v", "hvc1", "-x265-params", "log-level=error:keyint=250", "-pix_fmt", "yuv420p"]),
    "hevc-10": ("24", ["-c:v", "libx265", "-tag:v", "hvc1", "-x265-params", "log-level=error:keyint=250", "-pix_fmt", "yuv420p10le"]),
    "offset": ("24", [*X264, "-output_ts_offset", "0.4"]),
}


def check(work, host, runtime, plugins, ffmpeg):
    exe = work / "sequential"
    subprocess.run(["zig", "build-exe", "-O", "safe", "--dep", "session", "-Mroot=tests/system/delivery/sequential.zig", "-O", "safe", "-lc",
                    "-framework", "AudioToolbox", "-Msession=src/host/session.zig", f"-femit-bin={exe}"], cwd=ROOT, check=True)
    movies = {}
    for name, (rate, codec) in CASES.items():
        movies[name] = work / f"{name}.mov"
        subprocess.run([ffmpeg, "-v", "error", *(s.format(rate=rate) for s in SOURCE), *codec, movies[name]], check=True)
    movies["rotated"] = work / "rotated.mov"
    subprocess.run([ffmpeg, "-v", "error", "-display_rotation", "90", "-i", movies["b-frames"], "-c", "copy", movies["rotated"]], check=True)
    movies["variable"] = work / "variable.mov"
    # Uneven gaps between pictures, so no fixed frame length can be assumed.
    subprocess.run([ffmpeg, "-v", "error", *(s.format(rate="60") for s in SOURCE), "-vf",
                    "select='not(mod(n\\,5))+not(mod(n\\,7))'", "-fps_mode", "vfr", *X264, movies["variable"]], check=True)

    def compare(item):
        name, path = item
        prepare_services(host, work / ('home-' + name), runtime=runtime)
        client = Client(host, home=work / ("home-" + name), mode="isolated")
        client.env.update(CUTRANS_RUNTIME=str(runtime))
        with client as c:
            for package in ("ct.media", "ct.decode", "ct.decode.video"):
                c.call("install", path=str(plugins / (package + ".cti")))
            c.call("env.create", environment="movies")
            space = c.call("open", environment="movies")["space"]
            asset = c.call("asset.import", space=space, path=str(path))["id"]
            c.call("create", space=space, plugin="ct.decode.video", title=name, values={"asset": asset})
        return subprocess.run([exe], cwd=work, env=dict(client.env), check=True, timeout=240,
                              stderr=subprocess.PIPE, text=True).stderr

    # Every movie has its own profile, so the decoders never share a session.
    with ThreadPoolExecutor(5) as pool:
        print(*pool.map(compare, movies.items()), sep="", end="")
    print("PASS", len(movies), "movies")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        check(Path(tmp), *(Path(p).resolve() for p in sys.argv[1:4]), sys.argv[4])
