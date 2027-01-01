"""Check a state hit, a 100 ms render and a 120 ms replacement on the audio device."""
import argparse
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services
from sdk_fixture import copy_sdk
from playback.audio_meter import check_device, check_pcm, now_ns, wait_frames, wait_update
from playback.playback import ROOT

sys.path.insert(0, str(ROOT / "tools"))
from freeze import app, compiler, headless, release, save, sha, verify


# Only the latency and diagnostics depend on c->state. The synthetic PCM
# always depends on the same two things, the frame number and /level.
SOURCE = r"""
#include "Cutrans.h"
extern int usleep(unsigned int);
extern long write(int, const void *, size_t);
#define EVENT(name) write(2, "probe " name "\n", sizeof("probe " name "\n") - 1)

CTV ct_render(CT *c, CTV values) {
    int level = (int)c->number(c->get(values, "level"));
    int frames = (int)c->number(c->get(c->request, "frames"));
    double t = c->number(c->get(c->request, "t"));
    long first = (long)(t * c->number(c->get(c->request, "rate")) + 0.5);
    if (!c->get(c->state, "loaded")) {
        c->put(c, c->state, "loaded", c->boolean(c, 1));
        if (level == 1) EVENT("cold");
        else {
            EVENT("replacement");
            if (usleep(120000)) return c->fail(c, "replacement sleep interrupted");
        }
    }
    if (first <= 36000 && first + frames > 36000) {
        EVENT("middle");
        if (usleep(100000)) return c->fail(c, "middle sleep interrupted");
    }
    void *out;
    CTV pcm = c->buffer(c, frames * 4, &out);
    for (int i = 0; i < frames; ++i) {
        long value = ((first + i) * 31) % 262139 - 131069;
        ((float *)out)[i] = (float)(level * value) / 4194304.0f;
    }
    CTV result = c->object(c);
    c->put(c, result, "channels", c->num(c, 1));
    c->put(c, result, "pcm", pcm);
    c->put(c, result, "latency", c->num(c, 0));
    return result;
}
"""


def packages(sdk, work, env):
    src = work / "slow"
    src.mkdir()
    (src / "plugin.c").write_text(SOURCE)
    save(src / "plugin.json", dict(name="test.slow", abi=49, title="慢速音频测试",
         requires=["ct.media"], projection="ct.audio",
         schema=dict(type="object", fields=dict(
             level=dict(type="number", title="电平", default=1, min=1, max=2),
             note=dict(type="number", title="备注", default=0)))))
    for folder in (sdk / "deps/ct.media", src):
        output = work / (folder.name + ".cti")
        deps = ["--lib", sdk / "deps/ct.media"] if folder == src else []
        subprocess.run([sys.executable, "-B", sdk / "pack.py", folder, output, *deps],
                       cwd=work, check=True, env=env, stdout=subprocess.DEVNULL)
        yield output


def exercise(c, events):
    space = c.call("blank")["space"]
    item = c.call("create", space=space, plugin="test.slow")["id"]
    def patch(revision, field, value):
        result = c.call("patch", space=space, id=item, revision=revision,
                        patches=[dict(op="replace", path="/" + field, value=value)])
        assert result["revision"] == revision + 1, result

    sent = now_ns()
    start = c.call("playback.start", space=space, id=item, silent=True)
    assert sent <= start["startedNs"] <= now_ns(), start
    session = start["session"]
    steady = wait_frames(c, session, 48000)
    check_device(steady)
    assert steady["maxRenderNs"] >= 100_000_000, steady
    patch(1, "note", 1)
    # Consume more than the whole read-ahead before testing cache retention.
    skipped = wait_frames(c, session, steady["outputFrames"] + 36000)
    check_device(skipped)
    assert skipped["observedRevision"] == skipped["revision"] == 2 and skipped["skippedUpdates"] == 1, skipped
    assert skipped["switches"] == 0 and skipped["blocks"] > steady["blocks"], skipped
    assert events() == ["cold", "middle"], events()
    sent = now_ns()
    patch(2, "level", 2)
    observed = wait_update(c, session, sent)
    wait_frames(c, session, skipped["outputFrames"] + 48000)
    final = c.call("playback.stop", session=session)
    check_device(final)
    assert events() == ["cold", "middle", "replacement"], events()
    assert final["observedRevision"] == final["revision"] == 3, final
    assert final["switches"] == final["skippedUpdates"] == 1, final
    latency = start["startedNs"] + final["firstUpdateNs"] - sent
    assert final["maxRenderNs"] >= 120_000_000 and 120_000_000 <= latency <= observed, final
    n, cut = final["outputFrames"], final["firstUpdateFrame"]
    # Allow for a callback straddling the request. Verify both sustained
    # playback of the old version and at least 0.5 s of the replacement.
    assert skipped["outputFrames"] + 4800 <= cut <= n - 24000, final
    assert final["peak"] > 1.9 * skipped["peak"], final
    assert final["firstBlendFrames"] == 256, final
    samples = bytearray(n * 4)
    for i in range(n):
        gain = 1 + max(0, min(256, i-cut+1))/256
        struct.pack_into("<f", samples, i * 4, gain * ((31*i) % 262139 - 131069) / 4194304)
    return dict(steady=steady, skipped=skipped, final=final, events=events(),
                edit_to_callback_ns=latency, edit_to_observed_update_ns=observed,
                reference_checksum=check_pcm(final["checksum"], n, samples))


def run(work, host, sdk, runtime, frozen):
    sys.path.insert(0, str(sdk))
    from client import Client
    if not frozen:
        host = shutil.copy2(host, work / host.name)
    log = work / "events.log"
    prepare_services(host, work / 'profile', runtime=runtime)
    c = Client(host, home=work / "profile", mode="isolated")
    c.env.update(HOME=str(work), TMPDIR=str(work) + "/", CFFIXED_USER_HOME=str(work),
                 CUTRANS_RUNTIME=str(runtime), CUTRANS_TEST_EVENTS=str(log))
    c.command = ["/bin/sh", "-c", 'exec "$@" 2>"$CUTRANS_TEST_EVENTS"', "mcp", *c.command]
    def events():
        return [s[6:] for s in log.read_text().splitlines() if s.startswith("probe ")]
    paths = list(packages(copy_sdk(sdk, work / "SDK"), work, c.env))
    try:
        with c:
            for package in paths:
                c.call("install", path=str(package))
            result = exercise(c, events)
    finally:
        if log.exists():
            print(log.read_text(), file=sys.stderr)
    result.update(frozen=frozen, host=sha(host), runtime=sha(runtime),
                  packages={p.name: sha(p) for p in paths})
    name = "playback-slow.json" if frozen else "dev-playback-slow.json"
    save(Path(os.environ["CUTRANS_PROOF_DIR"]) / name, result)
    print(result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", type=Path)
    parser.add_argument("--runtime", type=Path)
    args = parser.parse_args()
    if bool(args.host) != bool(args.runtime):
        parser.error("pass --host and --runtime together")
    frozen = not args.host
    if frozen:
        verify()
    host = args.host or release / app / headless
    sdk = release / "SDK" if frozen else ROOT / "sdk"
    runtime = args.runtime or release / "Runtime" / compiler
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        run(Path(tmp), host.resolve(strict=True), sdk, runtime.resolve(strict=True), frozen)
