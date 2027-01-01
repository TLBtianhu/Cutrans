"""Cross-check per-reference audio locations against actual PCM and mixer demand."""
import json
import math
import os
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import install_packages, prepare_services
from packages.effects import pcm

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "sdk"))
from client import Client, ToolError


def track(key):
    return dict(collection="tracks", key=key)


def row(key, **fields):
    return {"$id": key, **fields}


def check(work, host, runtime, plugins):
    prepare_services(host, work / 'home', runtime=runtime, services=("mcp", "encode.wav"))
    client = Client(host, home=work / "home", mode="isolated")
    client.env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/",
                      CUTRANS_HOME=str(work / "home"), CUTRANS_RUNTIME=str(runtime))
    with client as c:
        install_packages(c, plugins, "ct.score", "ct.score.tracks", "ct.track.extract", "ct.tracks",
                         "ct.fx.limiter", "ct.mixer")
        space = c.call("blank")["space"]

        def make(plugin, **values):
            return c.call("create", space=space, plugin=plugin, values=values)["id"]

        def listen(item, t=.5, rate=48000, frames=251):
            req = dict(t=t, rate=rate, frames=frames)
            return pcm(c.call("observe", space=space, id=item, request=req))

        def audio(t, rate=None):
            return dict(signal="audio", t=t, **({} if rate is None else dict(rate=rate)))

        def locate(item, path, t, rate=None, **options):
            req = dict(position=audio(t, rate), **options)
            return c.call("locate", space=space, id=item, path=path, request=req)["positions"]

        def replace(item, path, value):
            revision = c.call("state", space=space)["revision"]
            c.call("patch", space=space, id=item, revision=revision,
                   patches=[dict(op="replace", path=path, value=value)])

        sheet = make("ct.score.sheet", bpm=60, notes=[dict(beat=0, duration=3, pitch=69)])
        voice = make("ct.score", source=sheet, instrument="organ")
        players = make("ct.score.tracks", tracks=[row("wind", source=sheet, instrument="organ")])
        wind = make("ct.track.extract", source=players, track="wind")
        start = .123456
        tracks = make("ct.tracks", tracks=[row("one", source=voice, start=start),
                                           row("two", source=voice, start=-.25)])
        first = make("ct.track.extract", source=tracks, track="one")
        second = make("ct.track.extract", source=tracks, track="two")
        limiter = make("ct.fx.limiter")
        bus = make("ct.mixer", tracks=[row("lead", source=tracks, member="one", sidechain=voice,
                                           inserts=[row("limit", processor=limiter)])])
        a, b = "/tracks/@one/source", "/tracks/@two/source"
        lead = "/tracks/@lead/"
        rev = c.call("state", space=space)["revision"]
        assert locate(voice, "/source", .5) == [dict(position=audio(.5))]
        assert locate(players, "/tracks/@wind/source", .5, reverse=True) == [dict(position=audio(.5), member=track("wind"))]
        assert locate(first, "/source", .5) == [dict(position=audio(.5), member=track("one"))]
        assert locate(first, "/source", .5, reverse=True, member=track("two")) == []
        assert locate(bus, lead + "source", .5) == [dict(position=audio(.5), member=track("one"))]
        assert locate(bus, lead + "source", .5, reverse=True, member=track("one")) == [dict(position=audio(.5))]
        assert locate(bus, lead + "source", .5, reverse=True, member=track("two")) == []
        assert locate(bus, lead + "sidechain", .5) == [dict(position=audio(.5))]
        assert locate(bus, lead + "inserts/@limit/processor", .5) == [dict(position=audio(.5))]
        assert locate(tracks, a, .5, member=track("two")) == []
        assert locate(tracks, a, .5, branch="unexpected") == []
        implicit = locate(tracks, a, .5)[0]["position"]
        explicit = locate(tracks, a, .5, rate=48000)[0]["position"]
        assert implicit["t"] == explicit["t"] and explicit["rate"] == 48000
        assert locate(tracks, b, .5) == [dict(position=audio(.75))]
        assert listen(second) == listen(voice, .75)
        assert listen(wind) == listen(voice)
        results = {}
        slot = dict(space=space, observer="audio", viewId="detail")
        for rate in (44100, 48000, 96000):
            origin = math.floor(start * rate + .5)
            # Choose a fractional cursor at which rounding (t - start) gives the wrong answer.
            t = .5 + (-.49 if start * rate > origin else .49) / rate
            local = rate // 2 - origin
            assert round((t - start) * rate) != local
            point = locate(tracks, a, t, rate=rate, member=track("one"))
            assert point == [dict(position=audio(local / rate, rate))], point
            back = locate(tracks, a, point[0]["position"]["t"], reverse=True, rate=rate)
            assert back == [dict(position=audio(.5, rate), member=track("one"))], back
            assert locate(tracks, a, (origin - 1) / rate, rate=rate) == []
            assert locate(tracks, a, origin / rate, rate=rate) == [dict(position=audio(0, rate))]
            assert not any(listen(first, (origin - 256) / rate, rate))
            assert listen(first, (origin - 1) / rate, rate) == bytes(8) + listen(voice, 0, rate, 250)
            source = listen(voice, point[0]["position"]["t"], rate)
            assert any(source) and source == listen(first, t, rate)
            # A compensated insert and a detector must agree across a block boundary.
            whole = listen(bus, t, rate)
            assert any(whole) and whole == listen(bus, t, rate, 53) + listen(bus, .5 + 53 / rate, rate, 198)
            # Set the sample clock once, at the root. Preserve the exact origin
            # on an ordinary return and follow the new sample on a synced return.
            for sync in (False, True):
                group = c.call("nav.enter", **slot, id=bus, path=lead + "source",
                               request=dict(position=audio(t, rate)))
                assert group["id"] == tracks and group["member"] == track("one"), group
                leaf = c.call("nav.enter", **slot, id=tracks, path=a, request=dict(member=group["member"]))
                assert leaf["id"] == voice and leaf["position"] == point[0]["position"], leaf
                request = dict(sync=True, position=dict(t=(local + 7) / rate)) if sync else {}
                parent = c.call("nav.back", **slot, request=request)
                assert parent["id"] == tracks, parent
                if sync:
                    assert parent["member"] == track("one"), parent
                root = c.call("nav.back", **slot, request=dict(sync=sync))
                expected = (rate // 2 + 7) / rate if sync else t
                assert root["id"] == bus and root["position"] == parent["position"] == audio(expected, rate), (root, parent)
            results[rate] = dict(origin=origin, cursor=t, local=local, frames=len(source) // 8)
        assert c.call("state", space=space)["revision"] == rev
        values = c.call("read", space=space, id=tracks)["value"]
        values["tracks"].reverse()
        c.call("write", space=space, id=tracks, revision=rev, values=values)
        assert locate(tracks, b, .5) == [dict(position=audio(.75))]
        assert locate(tracks, a, .5) == [dict(position=audio(results[48000]["local"] / 48000))]
        assert listen(second) == listen(voice, .75)

        # The referenced composition stays the same, but another editor points
        # the mixer at a different member. Never sync to the wrong track.
        c.call("nav.enter", **slot, id=bus, path=lead + "source", request=dict(position=audio(.5)))
        replace(bus, lead + "member", "two")
        try:
            c.call("nav.back", **slot, request=dict(sync=True, position=dict(t=1)))
        except ToolError as exc:
            assert exc.payload["err"] in ("NoLocation", "StaleReference"), exc
        else:
            raise AssertionError("synced across a changed member")
        assert c.call("nav.state", **slot)["depth"] == 1
        assert c.call("nav.back", **slot)["position"] == audio(.5)
        assert locate(bus, lead + "source", .5) == [dict(position=audio(.5), member=track("two"))]

        # Valid reference, deliberately impossible channel. Any actual read must fail.
        bad = make("ct.mixer", tracks=[dict(source=voice, input=3)])

        def must_read(item):
            try:
                listen(item)
            except ToolError as exc:
                assert "声道" in str(exc), exc
                return
            raise AssertionError(f"missing dependency on invalid input, item {item}")

        must_read(bad)
        grouped = make("ct.tracks", tracks=[row("ok", source=voice), row("bad", source=bad)])
        dry = listen(voice)
        assert listen(make("ct.track.extract", source=grouped, track="ok")) == dry
        assert listen(make("ct.mixer", tracks=[dict(source=grouped, member="ok")])) == dry
        must_read(make("ct.mixer", tracks=[dict(source=grouped, member="bad")]))
        delayed = make("ct.tracks", tracks=[row("future", source=bad, start=1)])
        isolated = make("ct.track.extract", source=delayed, track="future")
        assert not any(listen(isolated))
        replace(delayed, "/tracks/@future/start", 0)
        must_read(isolated)
        replace(delayed, "/tracks/@future/mute", True)
        assert not any(listen(isolated))
        cases = [
            ({}, dict(mute=True), []),
            (dict(solo=True), {}, []),
            ({}, dict(sendOnly=True), []),
            ({}, dict(group="unused"), [row("unused", sendOnly=True)]),
            ({}, dict(group="unused"), [row("unused", mute=True)]),
        ]
        for main, other, groups in cases:
            mix = make("ct.mixer", tracks=[dict(source=voice, **main), dict(source=bad, **other)], groups=groups)
            assert listen(mix) == dry, (main, other, groups)
        # A sendOnly group can still be required by a send or by a detector.
        for groups in ([row("key", sendOnly=True, sends=[dict(group="main")]), row("main")],
                       [row("key", sendOnly=True), row("main", sidechain="key")]):
            mix = make("ct.mixer", tracks=[dict(source=voice, group="main"), dict(source=bad, group="key")],
                       groups=groups)
            must_read(mix)
        return dict(rates=results, navigation=["restore", "sync", "changedMemberRejected"],
                    skippedBranches=len(cases), requiredRoutes=["send", "sidechain"])


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        report = check(Path(tmp).resolve(), *(Path(p).resolve() for p in sys.argv[1:4]))
        Path(os.environ["CUTRANS_PROOF_DIR"], "tracks_location.json").write_text(json.dumps(report, indent=2))
        print("PASS", report)
