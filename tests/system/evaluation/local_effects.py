"""Check same-format layer and stem processing using independent SDK sources."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import install_packages

TITLE = "局部调整"
W, H = 160, 90


def sha(data):
    return hashlib.sha256(data).hexdigest()


def requests(frame, target):
    assert not frame["stats"]["truncated"]
    return [s["request"] for s in frame["stats"]["samples"] if s["id"] == target]


def sources(work, sdk):
    from evaluation import rig_demand as layers, audio_demand as audio

    tiles = layers.fixture(work, sdk)
    integer = dict(type="integer", min=0, max=256)
    signal = audio.pack(work, sdk, "probe.pcm", audio.SOURCE, dict(base=dict(type="number"), latency=integer),
                        "ct.audio", sdk / "deps/ct.media")
    stage = audio.pack(work, sdk, "probe.stage", audio.PROCESSOR, dict(history=integer, ahead=integer),
                       "ct.processor", sdk / "deps/ct.processor")
    # Some producers expose alternative mixes, not summable contributions.
    # Reuse the same sample bytes to isolate the effect of that contract.
    src = work / "probe.independent"
    src.mkdir()
    spec = dict(name=src.name, title=src.name, abi=49, projection="ct.multitrack", requires=["ct.multitrack"],
                publish=dict(tracks=dict(source="/source")),
                schema=dict(type="object", fields=dict(source=dict(type="ref", format="ct.multitrack", required=True))))
    (src / "plugin.json").write_text(json.dumps(spec))
    (src / "plugin.c").write_text(r"""
#include "Cutrans.h"
CTV ct_render(CT *c, CTV values) {
    CTV p=c->read(c,(uint64_t)c->number(c->get(values,"source")),NULL);
    CTV out=p ? c->clone(c,p) : NULL;
    if (out) c->put(c,out,"additive",c->boolean(c,0));
    return out;
}
""")
    independent = work / (src.name + ".cti")
    subprocess.run([sys.executable, "-B", sdk / "pack.py", src, independent, "--lib", sdk / "deps/ct.multitrack"],
                   cwd=work, check=True, stdout=subprocess.DEVNULL)
    return [tiles, signal, stage, independent]


class Scene:
    def __init__(self, client, title=TITLE):
        self.client = client
        self.space = client.call("open", environment=title)["space"]

    def call(self, op, **args):
        return self.client.call(op, space=self.space, **args)

    def read(self, i):
        return self.call("read", id=i)["value"]

    def make(self, plugin, **values):
        return self.call("create", plugin=plugin, values=values)["id"]

    def edit(self, i, path, value):
        self.call("patch", id=i, patches=[dict(op="replace", path=path, value=value)])

    def shot(self, i, query, player=None):
        return self.call("observe", id=i, request=query, stats=True, **({"player": player} if player else {}))

    def catalog(self, i, name):
        return self.call("catalog", id=i, collection=name)["items"]


def check_layers(s):
    from evaluation.rig_demand import row, layer

    src = s.make("probe.tiles", strict=True, layers=[
        row("spare"), row("base", name="同名"), row("wash", clip=True),
        row("tile", clip=True, name="同名"), row("hidden", visible=False)])
    fx = s.make("ct.layers.adjust", source=src)
    assert s.read(fx) == dict(source=src, adjustments=[])
    area = dict(x=24, y=9, width=18, height=9)
    q = dict(t=-.25, width=W, height=H, region=area, layerKeys=["tile"])
    before = s.shot(src, q)["summary"]
    assert s.shot(fx, q)["summary"] == before
    s.edit(fx, "/adjustments", [dict(layer="base", x=7, y=-2, opacity=.5),
                                dict(layer="tile", x=-2), dict(layer="tile", x=-1, y=2),
                                dict(layer="hidden", x=3, y=2)])
    local = s.read(fx)
    assert len({r["$id"] for r in local["adjustments"]}) == 4
    top = s.make("ct.layers.adjust", source=fx)
    assert s.catalog(top, "layers") == s.catalog(fx, "layers") == s.catalog(src, "layers")
    styles = s.shot(top, dict(q, styleOnly=True))
    assert styles["stats"]["bytes"] == 0 and all(r["styleOnly"] for r in requests(styles, src))
    actual = s.shot(top, q)
    items = actual["summary"]["layers"]
    assert [r["$id"] for r in items] == ["base", "wash", "tile"]
    assert items[0]["dependency"] and items[1]["dependency"] and items[0]["opacity"] == .5
    assert [{k: v for k, v in row.items() if k not in ("pixels", "mask")} for row in items] == styles["summary"]["layers"]
    # Each source pixel encodes global (x,y); its mask is zero left of x=20.
    # Both coordinates and the mask boundary must move with the base.
    pixel_reads = [r for r in requests(actual, src) if not r["styleOnly"]]
    assert len(pixel_reads) == 3
    windows = {tuple(r["layerKeys"]): r["region"] for r in pixel_reads}
    assert windows == {("base",): dict(area, x=17, y=11), ("wash",): area, ("tile",): dict(area, x=27, y=7)}
    assert all(r["t"] == q["t"] for r in requests(actual, src))
    mask = bytes(0 if x < 20 else 128 for y in range(9) for x in range(17, 35))
    assert items[0]["mask"]["sha256"] == sha(mask)
    image = s.call("observe", id=top, request=q, player="ct.canvas", delivery=dict(encoding="rgba"))
    # Base alpha 64, clipped wash 40, clipped tile 30. Nothing outside the tile contributes.
    pixels = base64.b64decode(image["rgba"], validate=True)
    expected = bytearray(W * H * 4)
    for y in range(9, 18):
        for x in range(27, 42):
            i = 4 * (y * W + x)
            expected[i:i+4] = bytes((x + 3, y - 2, ord("t"), 30))
    assert pixels == expected
    partial = dict(q, layerKeys=["hidden"], region=dict(x=0, y=0, width=9, height=6))
    hidden, = s.shot(top, partial)["summary"]["layers"]
    raw = b"".join(bytes((x-3, y-2, ord("h"), 255)) if x >= 3 and y >= 2 else bytes(4)
                   for y in range(6) for x in range(9))
    assert hidden["pixels"]["sha256"] == sha(raw) and hidden["mask"]["sha256"] == sha(bytes(54))
    off = s.shot(top, dict(partial, region=dict(x=0, y=0, width=2, height=1)))
    assert off["stats"]["bytes"] == 0
    assert s.shot(src, q)["summary"] == before
    member = layer("tile")
    pos = dict(width=W, height=H, x=27.5, y=9, t=-.25)

    def locate(p, reverse=False):
        return s.call("locate", id=fx, path="/source", request=dict(
            member=member, position=p, reverse=reverse))["positions"]

    upstream = dict(pos, x=30.5, y=7)
    assert locate(pos) == [dict(position=upstream, member=member)]
    assert locate(upstream, True) == [dict(position=pos, member=member)] and not locate(dict(pos, y=0))
    s.edit(fx, "/adjustments/1/opacity", 0)
    zero = s.shot(top, dict(q, styleOnly=True))
    assert [r["$id"] for r in zero["summary"]["layers"]] == ["tile"]
    s.call("undo")
    s.edit(src, "/strict", False)
    all_rows = s.shot(top, dict(q, layerKeys=[]))["summary"]["layers"]
    assert all_rows[3] == items[2] and all_rows[0]["$id"] == "spare"
    assert s.read(fx) == local
    return dict(pixels=sha(pixels), mask=sha(mask), hidden=sha(raw), selected=[r["$id"] for r in items],
                windows={k[0]: v for k, v in windows.items()}, location=upstream, styleBytes=styles["stats"]["bytes"])


def check_audio(s):
    from client import ToolError
    from evaluation.audio_demand import pcm, row, stereo

    def signal(base, latency):
        return s.make("probe.pcm", base=base, latency=latency)

    main, other, side1, side2 = signal(.125, 5), signal(.0625, 99), signal(.25, 0), signal(.5, 15)
    src = s.make("ct.tracks", tracks=[row("a", name="同名", source=main), row("b", name="同名", source=other)])
    fx = s.make("ct.multitrack.insert", source=src)
    assert s.read(fx) == dict(source=src, inserts=[])
    q = dict(rate=48000, frames=10, t=100/48000)
    initial = s.shot(src, q)["summary"]
    assert s.shot(fx, q)["summary"] == initial
    first, second, skipped = [s.make("probe.stage", history=h, ahead=l) for h, l in [(8, 3), (2, 1), (21, 6)]]
    s.edit(fx, "/inserts", [dict(track="a", effect=first, side=side1),
                            dict(track="a", effect=skipped, side=other, bypass=True),
                            dict(track="a", effect=second, side=side2)])
    local = s.read(fx)
    assert len({r["$id"] for r in local["inserts"]}) == 3
    top = s.make("ct.multitrack.insert", source=fx)
    extract = s.make("ct.track.extract", source=top, track="a")
    one = s.shot(top, dict(q, trackKeys=["a"]))
    untouched = s.shot(top, dict(q, trackKeys=["b"]))
    together = s.shot(top, dict(q, trackKeys=["b", "a"]))
    assert together["summary"] == s.shot(top, q)["summary"]
    assert together["summary"]["tracks"] == one["summary"]["tracks"] + initial["tracks"][1:]
    assert untouched["summary"]["tracks"] == initial["tracks"][1:]
    assert together["summary"]["additive"] and together["summary"]["latency"] == 99 and one["summary"]["latency"] == 16
    for i in (main, side1, side2, first, second, skipped):
        assert not requests(untouched, i)
    assert not requests(one, other) and not requests(one, skipped)

    def windows(who):
        return [(round(r["rate"] * r["t"]), r["frames"]) for r in requests(together, who)]

    assert windows(main) == windows(side1) == [(90, 24)]
    assert windows(side2) == [(98, 13)] and windows(other) == [(100, 10)]

    def sample(i):
        return (.125 + i/4096 + (.25+(i-8)/4096)/2 + (.25+(i+3)/4096)/4
                + (.5+(i-2)/4096)/2 + (.5+(i+1)/4096)/4)

    expected = stereo(sample(i) for i in range(100, 110))
    summed = stereo(sample(i) + .0625 + i/4096 for i in range(100, 110))
    assert pcm(s.shot(extract, q)) == expected and pcm(s.shot(top, q, "ct.tracks")) == summed
    for rate in (44100, 48000, 96000):
        assert expected == b"".join(pcm(s.shot(extract, dict(t=i/rate, rate=rate, frames=n))) for i, n in [(100, 3), (103, 7)])
    for keys in (["a", "a"], [""], ["missing"]):
        try:
            s.shot(top, dict(q, trackKeys=keys))
        except ToolError:
            continue
        raise AssertionError(keys)

    # Add, rename, reorder upstream. There is no operation on the effect lists.
    a, b = s.read(src)["tracks"]
    s.edit(src, "/tracks", [b, row("new", source=main), dict(a, name="主唱")])
    catalog = s.catalog(top, "tracks")
    assert catalog == s.catalog(src, "tracks") and [r["$id"] for r in catalog] == ["b", "new", "a"]
    assert s.read(fx) == local and pcm(s.shot(extract, q)) == expected
    try:
        s.call("patch", id=src, patches=[dict(op="remove", path="/tracks/@a")])
    except ToolError as exc:
        assert "DanglingMember" in str(exc), exc
    else:
        raise AssertionError("删除被引用轨道却成功")
    s.call("undo")
    assert s.shot(src, q)["summary"] == initial

    # Compare a real EQ on one stem against the same EQ fed by a separate
    # single-track extractor. Recheck that the other stem is byte-identical.
    eq = s.make("ct.fx.equalizer", bass=6)
    wet = s.make("ct.multitrack.insert", source=src, inserts=[dict(track="a", effect=eq)])
    dry = s.make("ct.track.extract", source=src, track="a")
    rack = s.make("ct.rack", source=dry, chain=[dict(effect="processor", processor=eq)])
    selected = s.make("ct.track.extract", source=wet, track="a")
    block = dict(rate=48000, frames=2048, t=.75)
    actual = pcm(s.shot(selected, block))
    assert actual == pcm(s.shot(rack, block)) != pcm(s.shot(dry, block))
    assert s.shot(wet, block)["summary"]["tracks"][1] == s.shot(src, block)["summary"]["tracks"][1]
    independent = s.make("probe.independent", source=src)
    alt = s.make("ct.multitrack.insert", source=independent, inserts=[dict(track="a", effect=eq)])
    for keys in ([], ["a"], ["b"]):
        request = dict(block, trackKeys=keys)
        alt_result = s.shot(alt, request)["summary"]
        assert alt_result == dict(s.shot(wet, request)["summary"], additive=False)
    return dict(selected=sha(expected), mixed=sha(summed), eq=sha(actual), catalog=catalog,
                windows=dict(main=windows(main), side1=windows(side1), side2=windows(side2), unchanged=windows(other)),
                latency=one["summary"]["latency"], fullLatency=together["summary"]["latency"],
                independentAdditive=alt_result["additive"])


def check_forms(connect, app, env, work, proof):
    # Start from a pair of empty lists, with a single possible processor.
    # The two different layers and two different tracks share the same label.
    title = "空调整表"
    with connect() as c:
        c.call("env.create", environment=title)
        s = Scene(c, title)
        tone = s.make("probe.pcm", base=.125)
        eq = s.make("ct.fx.equalizer", bass=6)
        pair = [{"$id": k, "name": "同名"} for k in ("first", "second")]
        art = s.make("ct.canvas", layers=[
            dict(pair[0], strokes=[dict(color="#107A83", size=.54, points=[dict(x=.5, y=.5)])]),
            dict(pair[1], strokes=[dict(color="#FFF1CD", size=.13, points=[dict(x=.56, y=.4)])])])
        tracks = s.make("ct.tracks", tracks=[dict(row, source=tone) for row in pair])
        picture = s.make("ct.layers.adjust", source=art)
        sound = s.make("ct.multitrack.insert", source=tracks)

    def panel(i, theme, path, script):
        out = work / "targets.json"
        shot = proof / (path + "-" + theme + ".png")
        command = [app, "--studio", "--silent", "--environment", title, "--id", str(i),
                   "--nanoui-" + theme, "--nanoui-snapshot=" + str(shot),
                   f"--nanoui-script=resize:1060x800;live:0.3;{script};live:0.3;targets:{out}"]
        proc = subprocess.run(command, env=env, cwd=work, capture_output=True, text=True, timeout=90)
        assert not proc.returncode, proc.stderr[-1200:]
        body = json.loads(proc.stdout)
        assert body["id"] == i and not body["message"] and not body["layoutIssue"], (body["id"], body["message"], body["layoutIssue"])
        with connect() as c:
            row, = Scene(c, title).read(i)[path]
        return row, [r["id"] for r in json.loads(out.read_bytes()) if r["available"]]

    results = {}
    for i, path, member, src, collection in [(picture, "adjustments", "layer", art, "layers"),
                                             (sound, "inserts", "track", tracks, "tracks")]:
        row, controls = panel(i, "light", path, f"id:list/add/{path}")
        key = row["$id"]
        assert row[member] == "first", row
        if path == "inserts":
            assert row["effect"] == eq and not row["bypass"] and row["side"] == 0
        else:
            assert (row["x"], row["y"], row["opacity"]) == (0, 0, 1)
        field = f"{path}/@{key}/{member}"
        assert "field/" + field in controls, controls
        _, options = panel(i, "light", path, "id:field/" + field)
        prefix = f"option/{field}:#{src}/{collection}/"
        choices = {n for n in options if n.startswith("option/" + field)}
        assert choices == {prefix + "first", prefix + "second"}, choices
        option = prefix + "second"
        script = f"id:field/{field};id:{option}"
        expected = dict(row, **{member: "second"})
        if i == picture:
            script += f";id:field/{path}/@{key}/x;type:-6;key:enter"
            expected["x"] = -6
        next_row, active = panel(i, "dark", path, script)
        assert next_row == expected, next_row
        if i == sound:
            surface = f"surface/{sound}/{eq}/ct.fx.equalizer.editor/main/root.6/inserts/@{key}/effect"
            assert surface in active, [name for name in active if name.startswith("surface/")]
        results[path] = dict(key=key, option=option, initial=row, final=next_row)
    with connect() as c:
        s = Scene(c, title)

        def highlights(i):
            image = s.call("observe", id=i, player="ct.canvas", request=dict(width=W, height=H),
                           delivery=dict(encoding="rgba"))
            data = base64.b64decode(image["rgba"], validate=True)
            return {j for j in range(W*H) if data[4*j:4*j+4] == bytes.fromhex("fff1cdff")}

        original = highlights(art)
        assert original and highlights(picture) == {j - 6 for j in original}
        block = dict(rate=48000, frames=2048, t=.75)
        direct = s.shot(tracks, block)["summary"]["tracks"]
        wet = s.shot(sound, block)["summary"]["tracks"]
        assert direct[0] == wet[0] and direct[1]["pcm"] != wet[1]["pcm"]
        c.call("uninstall", plugin="ct.fx.equalizer.editor")
    with connect() as c:
        assert Scene(c, title).shot(sound, block)["summary"]["tracks"] == wet
    results["inserts"].update(surface=surface, afterRemovingEditor=wet[1]["pcm"]["sha256"])
    results["adjustments"]["translatedPixels"] = len(original)
    return results


def run(args, work, proof):
    from client import Client, install_services

    sdk = args.release / "SDK"
    plugins = args.plugins or args.release / "Plugins"
    exe = args.release / "Cutrans 0.49.app/Contents/MacOS"
    host = args.host or exe / "cutrans-headless"
    home = work / "home"
    env = dict(os.environ, CUTRANS_HOME=str(home), HOME=str(work), CFFIXED_USER_HOME=str(work),
               TMPDIR=str(work) + "/", CUTRANS_SERVICES=str(plugins))
    if args.runtime:
        env["CUTRANS_RUNTIME"] = str(args.runtime)
    fixtures = sources(work, sdk)
    install_services(host, home, plugins, env=env)

    def connect():
        client = Client(host, mode="isolated", home=home)
        client.env.update(env)
        return client

    with connect() as c:
        install_packages(c, plugins, "ct.layers.adjust", "ct.canvas", "ct.multitrack.insert", "ct.tracks",
                         "ct.track.extract", "ct.rack", "ct.fx.equalizer.editor")
        for path in fixtures:
            c.call("install", path=str(path))
        c.call("env.create", environment=TITLE)
        s = Scene(c)
        report = dict(layers=check_layers(s), tracks=check_audio(s))
        original = s.call("state")["comps"]
        assert not s.call("env.flush")["pending"]
    with connect() as c:
        assert Scene(c).call("state")["comps"] == original
    report["reopened"] = len(original)
    if not args.headless:
        app = args.desktop or exe / "cutrans"
        report["forms"] = check_forms(connect, app, env, work, proof)
        report["desktop"] = sha(app.read_bytes())
    report["host"] = sha(host.read_bytes())
    report["packages"] = {name: sha((plugins / (name + ".cti")).read_bytes())
                          for name in ("ct.layers.adjust", "ct.multitrack.insert")}
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, required=True)
    for option in ("plugins", "host", "desktop", "runtime"):
        parser.add_argument("--" + option, type=lambda x: Path(x).resolve(strict=True))
    parser.add_argument("--headless", action="store_true", help="仅核对 MCP 取样、保存和重开")
    args = parser.parse_args()
    args.release = args.release.resolve(strict=True)
    sys.path.insert(0, str(args.release / "SDK"))
    path = Path(os.environ["CUTRANS_PROOF_DIR"]) / "local-effects.json"
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        result = run(args, Path(tmp), path.parent)
    path.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
    print("通过", path)
