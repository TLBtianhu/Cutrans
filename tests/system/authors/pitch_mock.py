"""Run the same numerical checks before a host exists, with the SDK's mock CT callbacks."""
import base64
import ctypes
import json
import os
import subprocess
from types import SimpleNamespace


def run(work, archives, compare):
    import mock

    def load(archive):
        package = json.loads(archive.read_bytes())
        bitcode = work / (archive.stem + ".bc")
        bitcode.write_bytes(base64.b64decode(package["bitcode"]))
        native = bitcode.with_suffix(".dylib" if os.uname().sysname == "Darwin" else ".so")
        subprocess.run([os.environ.get("ZIG", "zig"), "cc", "-shared", "-O2", "-fPIC",
                        "-Wno-override-module", bitcode, "-o", native], check=True, cwd=work)
        return ctypes.CDLL(str(native)), json.loads(package["manifest"])

    tone, source = load(archives[1])
    tune, spec = load(archives[2])
    args = SimpleNamespace(read=[], asset=[], editor="", format=[], catalog=[], draw=False)
    refs = mock.Sources(args, spec, {})
    values = mock.normalize_logic(spec, dict(source=1), refs)
    upstream = []

    class ReadThrough(mock.Trial):
        def read(self, ctx, target, request):
            self.upstream(target)
            q = self.values[request or self.ct.request]
            upstream.append(q.copy())
            nested = mock.Trial(args, {}, q, refs, source, {}, source)
            try:
                return self.keep(nested.invoke(tone, "ct_render", nested.keep({})))
            finally:
                nested.close()

    t = ReadThrough(args, {}, {}, refs, spec, values, spec)
    try:
        values = t.invoke(tune, "ct_action", b"analyze", t.keep(values), t.keep({}))
        refs.asset.add(values["analysis"])
        report = dict(stored=t.reply["stored"], engines={})
        assets = t.assets
    finally:
        t.close()
    assert len(upstream) == 1 and upstream[0]["frames"] == 40 * 48000
    assert round(upstream[0]["t"] * 48000) == 576001
    values["boundary"] = 12345
    values["notes"][1]["shift"] = 3
    max_read = 0

    def render(q):
        nonlocal max_read
        upstream.clear()
        trial = ReadThrough(args, {}, q, refs, spec, values, spec)
        trial.assets = assets
        try:
            audio = trial.invoke(tune, "ct_render", trial.keep(values))
            mock.check_display("ct_render", "audio", audio, q)
            assert len(upstream) <= 1
            if upstream:
                w = upstream[0]
                assert w["rate"] == 48000
                if q["frames"] == 1600:
                    max_read = max(max_read, int(w["frames"]))
            return bytes(audio["pcm"])
        finally:
            trial.close()

    for engine in ("waveform", "model"):
        values["engine"] = engine
        report["engines"][engine] = {}
        for rate in (44100, 48000, 96000):
            result = compare(render, engine, rate)
            print("SDK mock", engine, rate, result, flush=True)
            report["engines"][engine][rate] = result
    assert 1600 < max_read < 48000
    report["max_upstream_frames_for_1600"] = max_read
    return report
