"""Large binary snapshot, durability and restart checks against the MCP host."""
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import statistics
import struct
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services
import disk

ROOT = Path(__file__).resolve().parents[3]
SOURCE = r"""
#include "audio/PCM.h"
CTV ct_render(CT *c, CTV v) {
    CTAudioWindow w;
    if (!ct_audio_window(c, c->request, &w)) return c->fail(c, "window");
    uint64_t id = c->number(c->get(v, "file"));
    size_t length;
    const float *input = c->data(c->asset(c, id), &length);
    if (!input || (uintptr_t)input % 16 || input != c->data(c->asset(c, id), NULL))
        return c->fail(c, "invalid borrow");
    double gain = c->number(c->get(v, "gain"));
    void *p = NULL;
    CTV pcm = c->buffer(c, ct_pcm_size(w.frames, 1), &p);
    if (!pcm || !p) return c->fail(c, "pcm");
    for (uint32_t i = 0; i < w.frames; ++i) {
        int64_t at = w.first + i;
        if (at >= 0 && (uint64_t)at < length/4)
            ((float *)p)[i] = (float)(input[at] * gain);
    }
    return ct_audio_value(c, pcm, 1, 0);
}
"""


def package(tmp):
    sdk = shutil.copytree(ROOT / "sdk", tmp / "SDK")
    sys.path.insert(0, str(sdk))
    plugin = tmp / "test.rawpcm"
    plugin.mkdir()
    fields = dict(file=dict(type="asset", required=True),
                  gain=dict(type="number", default=1))
    request = dict(type="object", fields=dict(t=dict(type="number", default=0),
                  rate=dict(type="integer", default=48000, min=1), frames=dict(type="integer", default=2048, min=1)))
    manifest = dict(name=plugin.name, abi=46, title="素材取样", schema=dict(type="object", fields=fields),
                    formats={"test.sound": dict(present="audio", request=request)}, projection="test.sound")
    (plugin / "plugin.json").write_text(json.dumps(manifest))
    (plugin / "plugin.c").write_text(SOURCE)
    archive = tmp / "test.rawpcm.cti"
    subprocess.run([sys.executable, "-B", sdk / "pack.py", plugin, archive],
                   check=True, cwd=tmp, stdout=subprocess.DEVNULL)
    return archive


def sha(path):
    with path.open("rb") as f:
        h = hashlib.sha256()
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
        return h.hexdigest()


def rss_kib(pid):
    return int(subprocess.check_output(["ps", "-o", "rss=", "-p", str(pid)], text=True))


def extension_roundtrip(client, home, tmp):
    # The former .f32-only probe missed a write failure for .ctdata assets.
    source = tmp / "trace.ctdata"
    payload = struct.pack("<fffff", -.6, .6, .3, 60, 1)
    source.write_bytes(payload)
    with client() as c:
        c.call("env.create", environment="analysis")
        s = c.call("open", environment="analysis")["space"]
        item = c.call("asset.import", space=s, path=str(source))
        source.unlink()
        status = c.call("env.flush", space=s)
        assert status["savedRevision"] == 1 and not status["pending"] and status["error"] is None
    table = json.loads((home / "Environments/analysis/environment.json").read_bytes())["assets"]
    assert table["1"]["file"] == "Assets/1.ctdata"
    with client() as c:
        s = c.call("open", environment="analysis")["space"]
        c.call("asset.export", space=s, id=item["id"], path=str(source))
        assert source.read_bytes() == payload
    return table["1"]["file"]


def check(exe, runtime, tmp):
    os.environ.update(CUTRANS_RUNTIME=str(runtime), HOME=str(tmp), TMPDIR=str(tmp) + "/")
    archive = package(tmp)
    from client import Client, ToolError
    home = tmp / "home"
    source = tmp / "probe.f32"
    with source.open("wb") as f:
        block = struct.pack("<4f", .25, -.5, 0, .125) * 65536
        for _ in range(64):
            f.write(block)
    size = source.stat().st_size
    expected = sha(source)
    report = dict(host=sha(exe), plugin=sha(archive), runtime=sha(runtime),
                  bytes=size, digest=expected)
    path = home / "Environments/mix"
    manifest, blob = path / "environment.json", path / "Assets/1.f32"

    prepare_services(exe, home, runtime=runtime)
    def client():
        return Client(exe, home=home, mode="isolated")

    def call(op, **args):
        return c.call(op, space=space, **args)

    def set_gain(value):
        return call("patch", id=target, patches=[dict(op="replace", path="/gain", value=value)])["revision"]

    def sample(gain, first=0):
        result = call("observe", id=target, request=dict(t=first/48000, frames=4, rate=48000))
        data = struct.unpack("<4f", base64.b64decode(result["audio"])[-16:])
        assert data == (.25*gain, -.5*gain, 0, .125*gain), (data, gain)

    def expect_error(op):
        try:
            call(op)
        except ToolError as error:
            return error.payload["err"]
        raise AssertionError(op)

    with client() as c:
        c.call("install", path=str(archive))
        c.call("env.create", environment="mix")
        space = c.call("open", environment="mix")["space"]
        before = time.perf_counter()
        item = call("asset.import", path=str(source))
        report["import_ms"] = round((time.perf_counter()-before)*1000, 3)
        assert item["sha"] == expected and item["size"] == size
        source.unlink()
        report["after_import"] = call("env.status")
        target = call("create", plugin="test.rawpcm", values=dict(file=item["id"]))["id"]
        sample(1, size//4 - 4)
        initial = call("env.flush")
        assert initial["savedRevision"] == initial["revision"] == 2 and not initial["pending"]
        assert initial["error"] is None and sha(blob) == expected
        stamp = blob.stat()
        marker = path / "next"
        highwater = marker.stat()
        rss = rss_kib(c.process.pid)
        timings, revisions = [], []
        for i in range(72):
            before = time.perf_counter()
            rev = set_gain((i + 1)/128)
            timings.append((time.perf_counter()-before)*1000)
            status = call("env.status")
            assert status["revision"] == rev >= status["savedRevision"]
            revisions.append(status["savedRevision"])
        assert revisions == sorted(revisions)
        sample(72/128)
        for i in range(64):
            call("undo")
        sample(8/128)
        assert expect_error("undo") == "NoUndo"
        for i in range(64):
            call("redo")
        sample(72/128)
        done = call("env.flush")
        assert done["revision"] == done["savedRevision"] == rev + 128 and not done["pending"]
        assert blob.stat().st_ino == stamp.st_ino and blob.stat().st_mtime_ns == stamp.st_mtime_ns
        assert marker.stat().st_ino == highwater.st_ino and marker.stat().st_mtime_ns == highwater.st_mtime_ns
        growth = rss_kib(c.process.pid) - rss
        assert growth < size//1024, growth
        saved = json.loads(manifest.read_bytes())
        assert disk.read(path)["assets"] == call("state")["assets"] and manifest.stat().st_size < 4096
        assert saved["assets"] == {str(item["id"]): dict(title="probe.f32", size=size, sha256=expected, file="Assets/1.f32")}
        report.update(manifest_bytes=manifest.stat().st_size, rss_growth_KiB=growth,
                      edits=len(timings), undo=64, redo=64, file_unchanged=True,
                      patch_median_ms=round(statistics.median(timings), 3),
                      patch_p95_ms=round(sorted(timings)[int(len(timings)*.95)], 3))
        # EOF without close/flush must still join the writer after a final undo.
        set_gain(.25)
        final = call("undo")["revision"]
        proc = c.process
    assert proc.returncode == 0 and sha(exe) == report["host"]
    assert json.loads(manifest.read_bytes())["revision"] == final
    with client() as c:
        space = c.call("open", environment="mix")["space"]
        assert call("env.status")["savedRevision"] == final
        sample(72/128)
        report["eof_after_undo"] = final
        # Interruption may lose a pending revision, never a flushed one.
        newest = set_gain(.5)
        c.process.send_signal(signal.SIGINT)
        report["interrupt_returncode"] = c.process.wait(timeout=10)
    with client() as c:
        space = c.call("open", environment="mix")["space"]
        got = call("env.status")["savedRevision"]
        assert got in (final, newest)
        sample(.5 if got == newest else 72/128)
        report["interrupt_reopened"] = got
        call("close")

        # A blocked asset directory rejects publication. The draft is still
        # available to export, and a failed close must not destroy the space.
        c.call("env.create", environment="blocked")
        folder = home / "Environments/blocked"
        obstacle = folder / "Assets"
        obstacle.write_bytes(b"test obstacle")
        space = c.call("open", environment="blocked")["space"]
        little = tmp / "little.bin"
        little.write_bytes(b"\xff\x00\xfe")
        small = call("asset.import", path=str(little))
        failed = expect_error("env.flush")
        status = call("env.status")
        assert status["error"] == failed and status["pending"] and status["savedRevision"] == 0
        assert disk.read(folder)["revision"] == 0
        assert expect_error("close") == failed
        rescue = tmp / "saved"
        call("env.export", path=str(rescue))
        leaf = f"{small['id']}.bin"
        assert (rescue / "Assets" / leaf).read_bytes() == little.read_bytes()
        obstacle.unlink()
        retried = call("env.flush")
        assert retried["savedRevision"] == 1 and not retried["pending"] and retried["error"] is None
        call("asset.delete", id=small["id"])
        call("env.flush")
        assert not (obstacle / leaf).exists()
        call("undo")
        call("close")
        assert (obstacle / leaf).read_bytes() == little.read_bytes()
        report.update(save_failure=failed, export_before_retry=True, retry=True, restored_after_delete=True)
        # Force an actual unpersisted allocation. The descriptor save cannot
        # succeed while this directory name is obstructed, even on fast disks.
        c.call("env.create", environment="crash")
        crash = home / "Environments/crash"
        obstacle = crash / "Assets"
        obstacle.write_bytes(b"test obstacle")
        space = c.call("open", environment="crash")["space"]
        issued = call("asset.import", path=str(little))["id"]
        c.process.kill()
        assert c.process.wait(timeout=10) == -signal.SIGKILL
    assert disk.read(crash)["revision"] == 0 and not disk.read(crash)["assets"]
    assert int((crash / "next").read_bytes()) == issued + 1
    obstacle.unlink()
    with client() as c:
        space = c.call("open", environment="crash")["space"]
        state = call("state")
        assert state["revision"] == 0 and state["next"] == issued + 1 and not state["assets"]
        copied = tmp / "recovered"
        call("env.export", path=str(copied))
        assert int((copied / "next").read_bytes()) == issued + 1
        new = call("asset.import", path=str(little))["id"]
        assert new == issued + 1
        call("close")
        c.call("env.import", path=str(copied), environment="restored")
        space = c.call("open", environment="restored")["space"]
        assert call("asset.import", path=str(little))["id"] == new
        report.update(id_before_kill=issued, id_after_restart=new, id_after_export_import=new)
    report["extension_roundtrip"] = extension_roundtrip(client, home, tmp)
    assert sha(exe) == report["host"]
    return report


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as folder:
        result = check(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), Path(folder))
        out = json.dumps(result, ensure_ascii=False, indent=2)
        (Path(os.environ["CUTRANS_PROOF_DIR"]) / "asset32.json").write_text(out + "\n")
        print(out)
