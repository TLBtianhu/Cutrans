"""Run with python3 -B verify.py RELEASE_DIR inside a managed Cutrans task."""
import base64
import json
import math
import os
from pathlib import Path
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import time


PLUGIN = "labx.probe"
ENVIRONMENT = "左右声道测试"
SOURCE = Path(__file__).resolve().parent
GUI_VALUES = dict(channel="仅右", duration=1300, frequency=1200, level=-18)
MCP_VALUES = dict(channel="左右反相", duration=1300, frequency=600, level=-24)


def desktop(program, root, theme, steps):
    proc = subprocess.run([
        program, "--studio", "--silent", "--environment", ENVIRONMENT,
        "--nanoui-" + theme, "--nanoui-snapshot=" + str(root / (theme + ".png")),
        "--nanoui-script=" + ";".join(["resize:840x600"] + steps),
    ], check=True, cwd=root, stdout=subprocess.PIPE, text=True, timeout=30)
    return json.loads(proc.stdout)


def form(root, name):
    rows = json.loads((root / name).read_text(encoding="utf-8"))
    return {row["id"][6:]: row["value"] for row in rows if row["id"].startswith("field/")}


def inspect_desktop(program, root, obj):
    steps = [f"id:composition/{obj['id']}", "id:tab/stage"]
    menu = desktop(program, root, "light", steps + [
        "id:field/channel", f"targets:{root / 'menu.json'}",
    ])
    assert menu["revision"] == obj["revision"]
    choices = json.loads((root / "menu.json").read_text(encoding="utf-8"))
    ids = {t["label"]: t["id"] for t in choices
           if t["id"].startswith("option/channel/") and t["available"]}
    assert set(ids) == {"双声道", "仅左", "仅右", "左右反相"}

    result = desktop(program, root, "dark", steps + [
        "id:field/frequency", "type:1200", "key:enter",
        "id:field/channel", "id:" + ids["仅右"],
        "id:field/level", "type:-22", "key:enter", f"targets:{root / 'edited.json'}",
        "id:studio/undo", f"targets:{root / 'undone.json'}",
        "id:transport/play", "live:0.6", "id:transport/pause",
    ])
    before, after = form(root, "edited.json"), form(root, "undone.json")
    assert after == dict(channel="仅右", duration="1300 ms", frequency="1200 Hz", level="-18.0 dBFS")
    assert before == dict(after, level="-22.0 dBFS")
    assert result["revision"] == obj["revision"] + 4 and result["id"] == obj["id"]
    a = result["audio"]
    assert result["peak"] == a["peak"] and result["callbacks"] == a["callbacks"] > 0
    assert result["underruns"] == a["underruns"] == a["missing_frames"] == 0
    assert a["output_frames"] == a["content_frame"] > 0 and a["first_signal_ns"] is not None
    return dict(beforeUndo=before, afterUndo=after, revision=result["revision"],
                optionId=ids["仅右"], peak=a["peak"], checksum=str(a["checksum"]),
                frames=a["output_frames"], callbacks=a["callbacks"], underruns=a["underruns"])


def audition(client, ref, gui=None, explicit=False):
    # Poll until the same number of frames has reached the device. Wall times vary.
    args = {"player": PLUGIN} if explicit else {}
    target = gui["frames"] if gui else 8192
    for attempt in range(3):
        status = client.call("playback.start", **ref, silent=True, **args)
        deadline = time.monotonic() + 6
        try:
            while status["outputFrames"] < target and time.monotonic() < deadline:
                time.sleep(0.001 if target - status["outputFrames"] < 3072 else 0.01)
                status = client.call("playback.status", session=status["session"])
        finally:
            stopped = client.call("playback.stop", session=status["session"])
        assert not stopped["playing"] and stopped["silent"] and stopped["missingFrames"] == 0
        assert status["outputFrames"] >= target and status["firstSignalNs"] is not None
        assert status["silent"] and status["player"] == PLUGIN and status["underruns"] == 0
        if gui and stopped["outputFrames"] != target:
            continue
        assert stopped["underruns"] == 0 and stopped["player"] == PLUGIN
        if gui:
            assert stopped["peak"] == gui["peak"] and stopped["checksum"] == gui["checksum"]
            assert stopped["revision"] == gui["revision"]
        return {k: stopped[k] for k in ("player", "playing", "silent", "revision", "rate",
                                         "outputFrames", "callbacks", "peak", "checksum", "underruns")}
    raise AssertionError("三次都没有采到与 GUI 帧数完全相同的设备计量")


def sample(client, ref, rate, first, frames):
    reply = client.call("observe", **ref, player=PLUGIN,
                        request=dict(rate=rate, frames=frames, t=first / rate))
    assert reply["transport"] == "audio" and reply["channels"] == 2 and reply["latency"] == 0
    wav = base64.b64decode(reply["audio"])
    assert wav[:4] == b"RIFF" and wav[8:12] == b"WAVE"
    offset = 12
    fmt = None
    while offset + 8 <= len(wav):
        key, size = struct.unpack_from("<4sI", wav, offset)
        offset += 8
        if key == b"fmt ":
            fmt = struct.unpack_from("<HHIIHH", wav, offset)
        elif key == b"data":
            assert fmt == (3, 2, rate, 8 * rate, 8, 32) and size == frames * 8
            return wav[offset:offset + size]
        offset += size + size % 2
    raise AssertionError("WAV 缺少 data")


def check_pcm(client, ref, values, rate):
    first = -73
    length = round(values["duration"] * rate / 1000)
    frames = length + 131
    data = sample(client, ref, rate, first, frames)
    b = sample(client, ref, rate, first + 1739, frames - 1739)
    a = sample(client, ref, rate, first, 1739)
    assert a + b == data
    error = 0.0
    peak = 10 ** (values["level"] / 20)
    for n, (left, right) in enumerate(struct.iter_unpack("<ff", data), first):
        edge = max(0, min(1, min(n, length - 1 - n) / (0.005 * rate)))
        reference = peak * edge * math.sin(math.tau * values["frequency"] * n / rate)
        assert math.isfinite(left) and math.isfinite(right)
        if values["channel"] == "仅右":
            assert left == 0
            error = max(error, abs(reference - right))
        else:
            assert left == -right
            error = max(error, abs(reference - left))
        if not (0 <= n < length):
            assert left == right == 0
    assert error < 1e-7
    return dict(rate=rate, frames=frames, maxError=error, splitEqual=True)


def main(release, root, proof):
    sdk = release / "SDK"
    tools = release / "Cutrans 0.46.app/Contents/MacOS"
    sys.path.insert(0, str(sdk))
    from client import install_services, Client

    home = root / "home"
    os.environ.update(CUTRANS_HOME=str(home), HOME=str(root), TMPDIR=str(root))
    os.environ.pop("CUTRANS_RUNTIME", None)
    package = root / (PLUGIN + ".cti")
    for arg in ["--check", package]:
        subprocess.run([sys.executable, "-B", sdk / "pack.py", SOURCE, arg], check=True, cwd=root)
    install_services(tools / 'cutrans-headless', home, sdk.parent / "Plugins")
    with Client(tools / "cutrans-headless", home=home, mode="isolated") as c:
        manifest = c.call("install", path=str(package))
        assert manifest["name"] == PLUGIN and "ui" not in manifest and "editors" not in manifest
        c.call("env.create", environment=ENVIRONMENT)
        space = c.call("open", environment=ENVIRONMENT)["space"]
        obj = c.call("create", space=space, plugin=PLUGIN)
        assert c.call("env.flush", space=space)["savedRevision"] == obj["revision"]

    gui = inspect_desktop(tools / "cutrans", root, obj)
    with Client(tools / "cutrans-headless", home=home, mode="isolated") as c:
        space = c.call("open", environment=ENVIRONMENT)["space"]
        ref = dict(space=space, id=obj["id"])
        read = c.call("read", **ref)
        assert read["value"] == GUI_VALUES and read["revision"] == gui["revision"]
        projection = c.call("observe", **ref)
        assert projection["transport"] == "value" and projection["value"] == GUI_VALUES
        default = audition(c, ref, gui)
        explicit = audition(c, ref, gui, explicit=True)
        rates = [44100, 48000, 96000]
        right = [check_pcm(c, ref, GUI_VALUES, rate) for rate in rates]
        patches = [dict(op="replace", path="/" + k, value=v)
                   for k, v in MCP_VALUES.items() if GUI_VALUES[k] != v]
        changed = c.call("patch", **ref, revision=read["revision"], patches=patches)
        assert c.call("read", **ref)["value"] == MCP_VALUES
        inverted = [check_pcm(c, ref, MCP_VALUES, rate) for rate in rates]
        edited = audition(c, ref)
        assert edited["revision"] == changed["revision"] == read["revision"] + 1
        assert abs(edited["peak"] - 10 ** (-24 / 20)) < 1e-5
        undo = c.call("undo", space=space, revision=changed["revision"])
        assert c.call("read", **ref)["value"] == GUI_VALUES
        assert undo["revision"] == changed["revision"] + 1
        assert check_pcm(c, ref, GUI_VALUES, 48000) == right[1]
        saved = c.call("env.flush", space=space)
        assert saved["revision"] == saved["savedRevision"] == undo["revision"] and not saved["pending"]
    report = dict(release=release.name, plugin=PLUGIN, gui=gui,
                  mcp=dict(default=default, explicit=explicit, observe=projection["transport"],
                           edit=MCP_VALUES, playback=edited, undoRevision=undo["revision"]),
                  pcm=dict(right=right, inverted=inverted), savedRevision=saved["savedRevision"],
                  notes=[
                      "枚举的中文选项在控件标识中采用百分号编码。先从 targets 读取标识可避免拼错。",
                      "GUI 结束计量不含播放器名。这里用唯一可用的音频播放器，并在相同帧数比较两端的峰值和校验和。",
                      "桌面的投影页显示参数 JSON，点播放可以直接试听。普通 observe 省略 player 返回参数，要取 WAV 需指定播放器。"
                  ])
    for theme in ("light", "dark"):
        file = root / (theme + ".png")
        (proof / file.name).write_bytes(file.read_bytes())
    (proof / "result.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                                       encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    with TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as folder:
        main(Path(sys.argv[1]).resolve(), Path(folder), Path(os.environ["CUTRANS_PROOF_DIR"]))
