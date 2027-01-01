"""Compare both sides of an uncommitted insertion using the GUI and real MCP media blocks."""
import base64
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import disk
from service_fixture import prepare_services
from editing.cut_slow import options, save, sha

PLUGIN = "lab.glow"
FORMAT = "lab.light"
SOURCE = r"""
const std = @import("std");
const ct = @import("cutrans");
export fn ct_render(raw: *ct.CT, v: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const q = c.request();
    const w: usize = @intFromFloat(c.number(q, "width"));
    const h: usize = @intFromFloat(c.number(q, "height"));
    const frames: usize = @intFromFloat(c.number(q, "frames"));
    const source: u64 = @intFromFloat(c.number(v, "source"));
    var gain: f32 = @floatCast(c.number(v, "gain"));
    if (source != 0) {
        const parent = c.read(source, null) orelse return null;
        const pcm = c.data(c.get(c.get(parent, "audio"), "pcm")) orelse return null;
        const level: f32 = @bitCast(std.mem.readInt(u32, pcm[0..4], .little));
        gain = level * @as(f32, if (c.number(q, "beat") >= 2) 2 else 1);
    }
    const image = c.buffer(w*h*4) orelse return null;
    const sound = c.buffer(frames*4) orelse return null;
    for (0..w*h) |i| {
        const lit = (i % w) * 8 / w <= @as(usize, @intFromFloat(gain * 8));
        image.bytes[i*4..][0..4].* = if (lit) .{30, 178, 150, 255} else .{23, 35, 56, 255};
    }
    for (0..frames) |i| {
        const sample = if (i%40 < 20) gain else -gain;
        std.mem.writeInt(u32, sound.bytes[i*4..][0..4], @bitCast(sample), .little);
    }
    const out = c.object() orelse return null;
    const audio = c.object() orelse return null;
    if (!c.putNumber(audio, "channels", 1) or !c.putNumber(audio, "latency", 0)) return null;
    c.put(audio, "pcm", sound.value);
    c.put(out, "image", image.value);
    c.put(out, "audio", audio);
    return out;
}
"""


def build(sdk, root, *, abi=49):
    folder = root / PLUGIN
    folder.mkdir()
    def obj(**fields):
        return dict(type="object", fields=fields)
    dims = {key: dict(type="integer", min=1, default=n, title=title)
            for key, n, title in [("width", 256, "宽度"), ("height", 128, "高度"),
                                  ("rate", 48000, "采样率"), ("frames", 4096, "采样帧数")]}
    params = obj(beat=dict(type="number", default=0, title="节拍"), **dims)
    logic = obj(source=dict(type="ref", format=FORMAT),
                gain=dict(type="number", min=0, max=1, default=.125))
    save(folder/"plugin.json", dict(abi=abi, name=PLUGIN, title="信号探针", projection=FORMAT,
                                   formats={FORMAT: dict(present="av", request=params)}, schema=logic))
    (folder/"plugin.zig").write_text(SOURCE)
    out = folder.with_suffix(".cti")
    subprocess.run([sys.executable, "-B", sdk/"pack.py", folder, out], cwd=root, check=True,
                   stdout=subprocess.DEVNULL)
    return out


def verify(args, work, proof):
    sys.path.insert(0, str(args.sdk))
    from client import Client, ToolError
    home = work/"user"
    folder = home/"Environments"/"取样复核"
    env = dict(os.environ, CUTRANS_HOME=str(home), CUTRANS_RUNTIME=str(args.runtime),
               HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work)+"/")
    prepare_services(args.host, home, env=env)
    client = Client(args.host, mode="isolated", home=home)
    client.env.update(env)
    report = {"desktop":sha(args.desktop), "host":sha(args.host)}
    with client as c:
        c.call("install", path=str(build(args.sdk, work)))
        c.call("env.create", environment=folder.name)
        s = c.call("open", environment=folder.name)["space"]
        assert c.call("create", space=s, plugin=PLUGIN, title="原信号")["id"] == 1
        rev = c.call("create", space=s, plugin=PLUGIN, title="下游画面与声音", values={"source":1})["revision"]
        c.call("env.flush", space=s)
        initial = disk.stamp(folder)
        steps = [{"op":"create", "as":"amp", "plugin":PLUGIN, "values":{"source":1}},
                 {"op":"rebind", "id":2, "from":1, "to":"amp", "path":"/source"}]
        plan = dict(space=s, revision=rev, steps=steps, preview=True)
        assert "sample" not in c.call("transaction", **plan)
        assert not c.call("transaction", **plan, target=2)["sample"]["comparison"]["changed"]
        for extra, expected in [(dict(target=2, preview=False), "PreviewRequired"),
                                (dict(includeBefore=True), "TargetRequired"),
                                (dict(target=3), "MissingComposition")]:
            try:
                c.call("transaction", **dict(plan, **extra))
            except ToolError as error:
                assert error.payload["err"] == expected, error.payload
            else:
                raise AssertionError(extra)
        pair = dict(plan, request={"beat":2}, target=2, includeBefore=True)
        content = c.request("tools/call", name="transaction", arguments=pair)["content"]
        assert [b["type"] for b in content] == ["image", "audio", "image", "audio", "text"]
        assert [b["_meta"]["cutrans.path"] for b in content[:-1]] == [
            ["sample", "comparison", "original"]]*2 + [["sample"]]*2
        assert len(content[-1]["text"]) < 4096
        sample = c.call("transaction", **pair)["sample"]
        assert sample["comparison"]["changed"]
        before = sample["comparison"]["original"]
        assert before["frame"] != sample["frame"]
        amplitudes = []
        for side, expected in [(before, .25), (sample, .5)]:
            assert side["request"]["beat"] == 2 and side["revision"] == rev
            raw = c.call("frame.get", space=s, frame=side["frame"], delivery={"encoding":"rgba"})
            rgba = base64.b64decode(raw["rgba"])
            assert len(rgba)==256*128*4 and rgba[1::4].count(178)==(1+int(expected*8))*32*128
            wav = base64.b64decode(side["audio"])
            assert wav[:4] == b"RIFF"
            peak, = struct.unpack_from("<f", wav, wav.index(b"data")+8)
            assert peak == expected
            amplitudes.append(peak)
        assert sample["image"] != before["image"]
        patch = dict(id=1, patches=[dict(op="replace", path="/gain", value=.25)],
                     space=s, target=2, request={"beat":2}, compare=True)
        assert "original" not in c.call("preview", **patch)["comparison"]
        trial = c.call("preview", **patch, includeBefore=True)
        for signal in ("image", "audio"):
            assert trial["comparison"]["original"][signal] == before[signal]
            assert trial[signal] == sample[signal]
        report.update(revision=rev, amplitudes=amplitudes, frameIds=[before["frame"], sample["frame"]],
                      metadataBytes=len(content[-1]["text"]), blocks=[b["type"] for b in content])
    assert disk.stamp(folder) == initial
    script = ["resize:840x600", "live:0.5", "id:usage/open", "id:usage/insert/2/source", "live:0.3",
              "id:usage/plugin/lab.glow/source", "live:0.3", "id:usage/review", "live:0.5",
              f"targets:{work}/initial.json", "id:usage/request/field/beat", "type:2", "key:enter",
              "live:0.5", f"targets:{work}/review.json"]
    def targets(name):
        return {x["id"]:x for x in json.loads((work/(name+".json")).read_bytes())}
    for theme in ("light", "dark"):
        state = json.loads(subprocess.check_output([
            args.desktop, "--studio", "--silent", "--environment", folder.name, "--id", "1",
            "--nanoui-"+theme, f"--nanoui-snapshot={proof}/media-review-{theme}.png",
            "--nanoui-script="+";".join(script)], cwd=work, env=env, timeout=40))
        assert state["revision"] == rev and not state["layoutIssue"] and not state["message"], state
        assert targets("initial")["usage/difference"]["label"] == "此处取样相同"
        shown = targets("review")
        assert shown["usage/difference"]["label"] == "此处取样有变化", shown
        captions = [shown["usage/"+key]["value"] for key in ("before", "after")]
        assert all(f"{n:.4f}" in value for n,value in zip(amplitudes, captions)), captions
        report[theme] = captions
        assert disk.stamp(folder) == initial
    save(proof/"media-review.json", report)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as root:
        verify(options(), Path(root), Path(os.environ["CUTRANS_PROOF_DIR"]))
