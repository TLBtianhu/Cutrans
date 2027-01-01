"""Distinguish possible uses, actual samples and before/after output through MCP."""
import base64
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import install_packages, prepare_services
from frontends.runtime import Peer
from packages.availability import refused
from packages.effects import pcm
from packages.picture import W, H, unpng
from client import Client
import disk


def row(key, **values):
    return {"$id": key, "name": "同名", **values}


def change(path, value):
    return [dict(op="replace", path=path, value=value)]


def check(work, host, runtime, plugins):
    home = work / "home"
    prepare_services(host, home, runtime=runtime, services=("mcp", "encode.wav", "encode.png"))
    client = Client(host, home=home, mode="attach")
    client.env.update(HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/",
                      CUTRANS_RUNTIME=str(runtime))
    with ExitStack() as stack:
        owner = stack.enter_context(Peer(dict(exe=host, settings=dict(cwd=work, env=client.env)), "serve"))
        owner.call("service.list")
        c = stack.enter_context(client)
        # The package can be installed before its processor interface. It
        # should become a candidate only when its dependencies are complete.
        insert = "ct.multitrack.insert"
        install_packages(c, plugins, "ct.tracks")
        pending = c.call("blank")["space"]
        item = c.call("create", space=pending, plugin="ct.tracks")["id"]
        c.call("install", path=str(plugins / (insert + ".cti")))
        assert not c.call("capabilities", space=pending, id=item)["consumers"]
        c.call("install", path=str(plugins / "ct.processor.cti"))
        ready = c.call("capabilities", space=pending, id=item)
        assert ready["revision"] == 1 and [r["plugin"] for r in ready["consumers"]] == [insert]
        c.call("close", space=pending)
        install_packages(c, plugins, "ct.tracks.editor", "ct.score", "ct.track.extract",
                         "ct.mixer", "ct.rack", "ct.fx.clip",
                         "ct.canvas", "ct.layers.adjust", "ct.canvas.image")
        c.call("env.create", environment="impact")
        space = c.call("open", environment="impact")["space"]
        directory = home / "Environments/impact"

        def call(op, **kw):
            return c.call(op, space=space, **kw)

        def create(plugin, **values):
            return call("create", plugin=plugin, values=values)["id"]

        def options(source):
            return call("capabilities", id=source)

        def ports(source):
            return {(r["plugin"], r["path"]): r for r in options(source)["consumers"]}

        sheet = create("ct.score.sheet", notes=[dict(beat=0, duration=1, pitch=69)])
        voice = create("ct.score", source=sheet)
        other = create("ct.score", source=sheet, gain=.25)
        group = create("ct.tracks", tracks=[row("voice", source=voice), row("repeat", source=voice),
                                           row("spare", source=other)])
        before = call("state")
        choices = options(group)
        assert choices["revision"] == before["revision"] and choices["format"] == "ct.multitrack"
        assert "ct.tracks" in choices["players"] and "ct.tracks.editor/main" in choices["editors"]
        assert choices["editors"] == call("editors", id=group)["editors"]
        incoming = ports(group)
        port = incoming[insert, "/source"]
        assert port["insertable"] and port["required"] and port["forwards"] == ["tracks"]
        assert not incoming["ct.mixer", "/tracks/*/source"]["insertable"]
        assert not incoming["ct.track.extract", "/source"]["insertable"]
        assert ("ct.rack", "/source") not in incoming
        assert not ports(voice)["ct.rack", "/chain/*/side"]["insertable"]
        assert ports(voice)["ct.rack", "/source"]["insertable"]
        c.call("plugin.set", plugin=insert, enabled=False)
        assert (insert, "/source") not in ports(group)
        c.call("plugin.set", plugin=insert, enabled=True)
        assert options(group) == choices and call("state") == before
        assert insert not in before["packages"]

        effect = create("ct.fx.clip")
        first = create(port["plugin"], source=group, inserts=[
            {"$id": "fx", "track": "voice", "effect": effect, "bypass": True}])
        second = create(insert, source=first)
        dry = create("ct.track.extract", source=second, track="voice")
        spare = create("ct.track.extract", source=second, track="spare")
        mix = create("ct.mixer", tracks=[row("dry", source=dry), row("spare", source=spare),
                                         row("direct", source=group, member="voice")])
        final = create("ct.rack", source=mix)
        canvas = create("ct.canvas", layers=[row("eye", strokes=[
            dict(color="#E34625", size=.8, points=[dict(x=.5, y=.5)])])])
        image_port = ports(canvas)["ct.layers.adjust", "/source"]
        assert image_port["insertable"] and image_port["forwards"] == ["layers"]
        adjusted = create(image_port["plugin"], source=canvas)
        still = create("ct.canvas.image", source=adjusted, layer="eye")
        before = call("state")
        revision = before["revision"]
        call("env.flush")
        saved = disk.files(directory)

        possible = call("impact", id=voice, revision=revision)
        nodes = {r["id"]: r["depth"] for r in possible["nodes"]}
        assert nodes == {voice: 0, group: 1, first: 2, second: 3, dry: 4, spare: 4, mix: 2, final: 3}
        assert len(nodes) == len(possible["nodes"]) and "affected" not in possible
        edges = [(r["id"], r["path"], r["from"]) for r in possible["references"]]
        assert len(edges) == len(set(edges)) == 10, edges
        assert {path for owner, path, src in edges if src == voice and owner == group} == {
            "/tracks/@voice/source", "/tracks/@repeat/source"}
        assert (mix, "/tracks/@dry/source", dry) in edges and (mix, "/tracks/@spare/source", spare) in edges
        affected = call("impact", id=first, path="/source", revision=revision)["affected"]
        assert {(r["id"], r["path"], r["value"], r["source"]) for r in affected} == {
            (first, "/inserts/@fx/track", "voice", group),
            (dry, "/track", "voice", second), (spare, "/track", "spare", second)}
        assert all(r["collection"] == "tracks" for r in affected)
        assert not call("impact", id=group, path="/tracks/@voice/source")["affected"]
        assert call("impact", id=mix, path="/tracks/@direct/source", revision=revision)["affected"] == [
            dict(id=mix, path="/tracks/@direct/member", value="voice", source=group, collection="tracks")]
        refused(c, "UnstablePath", "impact", space=space, id=group, path="/tracks/0/source", revision=revision)
        refused(c, "NotReference", "impact", space=space, id=voice, path="/gain")
        for op in ("capabilities", "impact"):
            refused(c, "StaleRevision", op, space=space, id=voice, revision=revision-1)

        request = dict(t=.125, rate=48000, frames=216)
        edit = dict(id=voice, patches=change("/gain", 0))
        results = {}

        def compare(label, source_edit, target, query, changed):
            trial = call("preview", **source_edit, target=target, request=query,
                         revision=revision, stats=True, compare=True, includeBefore=True)
            assert trial["preview"] and trial["id"] == target and trial["revision"] == revision
            diff = trial["comparison"]
            for k in ("before", "after"):
                assert re.fullmatch("[0-9a-f]{64}", diff[k])
            assert (diff["before"] != diff["after"]) == diff["changed"] == changed, label
            assert not trial["stats"]["truncated"] and not diff["beforeStats"]["truncated"]
            baseline = call("observe", id=target, request=query, stats=True)
            original = diff["original"]
            assert original["stats"] == diff["beforeStats"]
            for field in ("transport", "id", "revision", "request", "image", "audio", "value", "summary"):
                assert original.get(field) == baseline.get(field), (label, field)
            assert baseline["stats"]["samples"] == diff["beforeStats"]["samples"]
            ids = [step["id"] for step in trial["stats"]["samples"]]
            prior = [step["id"] for step in diff["beforeStats"]["samples"]]
            results[label] = dict(target=target, request=query, prior=prior, sampled=ids,
                                  before=diff["before"], after=diff["after"],
                                  changed=changed)
            return trial, baseline, ids

        trial, baseline, reads = compare("voice", edit, dry, request, True)
        assert voice in reads and other not in reads and effect not in reads
        assert any(pcm(baseline)) and pcm(trial) == bytes(216 * 2 * 4)
        reduced = pcm(trial)
        for target, name in [(spare, "unread"), (other, "unrelated")]:
            trial, baseline, reads = compare(name, edit, target, request, False)
            assert voice not in reads and any(pcm(trial)) and pcm(trial) == pcm(baseline)
        trial, baseline, reads = compare("switch", dict(id=dry, patches=change("/track", "spare")),
                                          dry, request, True)
        assert voice in results["switch"]["prior"] and other not in results["switch"]["prior"]
        assert other in reads and voice not in reads and pcm(trial) != pcm(baseline)
        # A sampled source can also change its inputs while delivering the same bytes.
        trial, baseline, reads = compare("afterNote", edit, dry, dict(request, t=9), False)
        assert voice in reads and pcm(trial) == pcm(baseline) == reduced
        trial, baseline, _ = compare("opaqueTracks", edit, second, dict(request, trackKeys=["voice"]), True)
        assert trial["summary"]["tracks"][0]["pcm"]["sha256"] == hashlib.sha256(reduced).hexdigest()
        assert trial["summary"] != baseline["summary"]
        trial, baseline, _ = compare("staticImage", dict(id=canvas, patches=change("/layers/@eye/opacity", 0)),
                                     still, dict(width=W, height=H), True)
        assert any(unpng(base64.b64decode(baseline["image"])))
        assert unpng(base64.b64decode(trial["image"])) == bytes(W * H * 4)
        plain = call("preview", id=sheet, patches=change("/bpm", 110))
        assert plain["value"]["bpm"] == 110 and "comparison" not in plain and "stats" not in plain
        assert call("preview", id=sheet, patches=change("/bpm", 110), compare=True)["comparison"]["changed"]
        refused(c, "ComparisonRequired", "preview", space=space, id=sheet,
                patches=change("/bpm", 110), includeBefore=True)
        refused(c, "UncomparableProjection", "preview", space=space, id=effect,
                patches=change("/input", 3), compare=True, request=request)
        refused(c, "MissingComposition", "preview", space=space, **edit, target=before["next"], compare=True)
        refused(c, "ReferenceCycle", "preview", space=space, id=final, target=dry,
                patches=change("/source", final), compare=True, request=request)
        assert call("state") == before and disk.files(directory) == saved
        assert owner.call("read", space=space, id=voice, path="/gain")["value"] == .6
        call("patch", revision=revision, **edit)
        assert pcm(owner.call("observe", space=space, id=dry, request=request)) == reduced
        owner.call("undo", space=space)
        assert call("state")["comps"] == before["comps"]
        assert any(pcm(call("observe", id=dry, request=request)))
        return dict(revision=revision, capabilities=choices, possible=possible, affected=affected, comparisons=results)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        report = check(Path(tmp), *(Path(p).resolve() for p in sys.argv[1:4]))
    Path(os.environ["CUTRANS_PROOF_DIR"], "impact.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print("PASS capabilities, transitive references, member paths, sampled requests and original outputs")
