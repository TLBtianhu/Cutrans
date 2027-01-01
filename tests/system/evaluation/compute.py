"""Run the entire factory composition set without editor or view packages.

python3 -B tools/dev_task.py run TASK -- python3 -B tests/system/evaluation/compute.py --release "$d"
"""
import argparse
import base64
import json
import os
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import disk
from packages.factory_matrix import COMPOSITIONS, USED, file_sha, observation, packages, sample_values, sha
from frontends.runtime import Peer
from delivery.signal_av import pcm


TITLE = "计算依赖复验"
KEY = dict(observer="editor", viewId="cut")
TIMELINE = "ct.edit.editor/timeline"
RANGE = dict(type="ct.timeline/range", value=dict(first=.125, span=4.875))
ENCODERS = {"ct.png", "ct.wav"}
FRAME = dict(width=320, height=180, t=.125, signal="image")
SOUND = dict(rate=48_000, frames=960, t=FRAME["t"])


def closure(specs, roots):
    used = set(roots)
    for name in reversed(specs):  # packages() checks that every dependency precedes its users.
        if name in used:
            used.update(specs[name].get("requires", []))
    return used


def create(c, roots):
    c.call("env.create", environment=TITLE)
    space = c.call("open", environment=TITLE)["space"]
    ids = {}
    first = ["ct.tts", "ct.tracks", "ct.decode", "ct.canvas", "ct.puppet", "ct.score.sheet",
             "ct.score", "ct.canvas.image", "ct.fx.equalizer", "ct.rack"]
    for name in first + sorted(roots - set(first)):
        values = sample_values(name, ids)
        if name == "ct.fx.equalizer":
            values = dict(bass=6)
        if name == "ct.rack":
            values = dict(source=ids["ct.score"], chain=[dict(effect="processor", processor=ids["ct.fx.equalizer"])])
        if name == "ct.edit":
            # Exercise an actual processor and a nonempty drawing at the same instant.
            values["tracks"][1]["clips"] = [dict(source=ids["ct.rack"], duration=4)]
        ids[name] = c.call("create", space=space, plugin=name, values=values)["id"]
    saved = c.call("env.flush", space=space)
    assert not saved["pending"] and not saved["error"] and saved["savedRevision"] == COMPOSITIONS
    return space, ids


def picture(c, space, ids):
    # A raw frame crosses the process boundary even on a machine with no codecs.
    image = c.call("observe", space=space, id=ids["ct.edit"], request=FRAME, delivery=dict(encoding="rgba"))
    pixels = base64.b64decode(image["rgba"], validate=True)
    assert len(pixels) == FRAME["width"] * FRAME["height"] * 4
    assert len(set(pixels[0::4])) > 1, "剪辑没有画出笔迹"
    return sha(pixels)


def sample(c, space, ids, specs, active):
    output = {}
    for name, ident in ids.items():
        target = dict(space=space, id=ident)
        expected = {owner + "/" + key for owner in active
                    for key, editor in specs[owner]["editors"].items() if editor["target"] == name}
        assert set(c.call("editors", **target)["editors"]) == expected, name
        spec = specs[name]

        def observe(transport=None, **params):
            frame = c.call("observe", **target, **params)
            if "editor" in params:
                assert frame["editor"] == params["editor"]
            return observation(frame, name, ident, COMPOSITIONS, spec["projection"], transport)

        for editor in sorted(expected):
            owner, key = editor.split("/")
            observe(specs[owner]["editors"][key]["as"], editor=editor)
        output[name] = observe()
        if "player" in spec:
            output[name + "/player"] = observe(spec["player"]["as"], player=name)

    def sound(name, **kw):
        return pcm(c.call("observe", space=space, id=ids[name], request=dict(SOUND, **kw)))

    audio = sound("ct.edit", signal="audio")
    assert len(audio) == SOUND["frames"] * 2 * 4 and any(audio)
    assert audio == sound("ct.rack") != sound("ct.score")
    output["raw"] = dict(rgba=picture(c, space, ids), pcm=sha(audio), imageRequest=FRAME,
                         audioRequest=dict(SOUND, signal="audio"))
    return output


def run(work, host, folder, runtime):
    specs, inventory = packages(folder)
    roots = {n for n, s in specs.items() if s.get("schema")}
    editors = {n for n, s in specs.items() if s.get("editors")}
    used = closure(specs, roots)
    extra = closure(specs, editors) - used
    assert len(roots) == COMPOSITIONS and len(used) == USED
    assert len(editors) == 30 and sum(len(specs[n]["editors"]) for n in editors) == 31
    assert extra == editors | {"ct.timeline", "ct.mixer.monitor"}
    assert all(not ({"editors", "viewTypes", "services", "uses"} & specs[n].keys()) for n in used)
    pins = {n: inventory[n]["digest"] for n in used}
    profile = work / "empty"
    target = profile / "Environments" / TITLE
    env = dict(os.environ, CUTRANS_HOME=str(profile), HOME=str(work), CFFIXED_USER_HOME=str(work),
               TMPDIR=str(work) + "/")
    for k in ("CUTRANS_SOURCE", "CUTRANS_RUNTIME", "CUTRANS_SERVICES", "CUTRANS_PROVIDERS"):
        env.pop(k, None)
    if runtime:
        env["CUTRANS_RUNTIME"] = str(runtime)
    launch = dict(exe=host, settings=dict(cwd=work, env=env))

    def install(c, names):
        for n in specs:
            if n in names:
                result = c.call("install", path=str(folder / (n + ".cti")))
                assert result == specs[n], n

    def receipts(names):
        found = disk.packages(profile)
        assert set(found) == names, set(found) ^ names
        assert all(len(rows) == 1 and rows[0]["digest"] == inventory[n]["digest"] for n, rows in found.items())

    report = dict(binary=file_sha(host), catalogue=file_sha(folder / "index.json"),
                  compositions=len(roots), packages=pins, editorPackages=sorted(editors), phases=[])
    with Peer(launch, "run", "--isolated") as c:
        assert c.call("plugins")["plugins"] == []
        install(c, used)
        receipts(used)
        assert not c.call("service.list")["services"]
        space, ids = create(c, roots)
        assert c.call("state", space=space)["packages"] == pins
        report["beforeCodecs"] = picture(c, space, ids)
        report["createPid"] = c.p.pid
    before = disk.stamp(target)
    copy = work / "handoff"
    for phase in ("compute", "installed", "removed", "restored"):
        active = editors if phase == "installed" else {"ct.edit.editor"} if phase == "restored" else set()
        with Peer(launch, "run", "--isolated") as c:
            if phase == "compute":
                install(c, ENCODERS)  # Only needed to transfer PNG and Float32 WAV to this test.
            elif phase == "installed":
                install(c, extra)
            elif phase == "removed":
                for name in reversed(specs):
                    if name in extra:
                        c.call("uninstall", plugin=name)
            else:
                install(c, {"ct.timeline", "ct.edit.editor"})
            installed = used | ENCODERS | (closure(specs, active) - used)
            receipts(installed)
            space = c.call("open", environment=TITLE)["space"]
            scope = dict(KEY, space=space)
            record = dict(phase=phase, pid=c.p.pid, installed=len(installed))
            if phase == "installed":
                c.call("view.create", **scope, id=ids["ct.edit"], position=dict(t=.625),
                       states=dict(timeline=RANGE))
                c.call("view", **scope, id=ids["ct.edit"], editor=TIMELINE)
                c.call("view.save", **scope, name="cut")
                c.call("view.remember", space=space, items=[KEY])
                c.call("view.flush")
                saved = c.call("view.read", **scope)["document"]
                assert saved["editor"] == TIMELINE and saved["states"]["timeline"] == RANGE
                original = disk.stamp(profile / "Views")
                report["view"] = saved
            elif phase in ("removed", "restored"):
                resumed = c.call("view.resume", space=space)
                assert len(resumed["views"]) == 1, resumed
                record["warnings"] = resumed["warnings"]
                doc = c.call("view.read", **scope)["document"]
                if phase == "removed":
                    for dependency in (TIMELINE, RANGE["type"]):
                        assert any(w["subject"] == dependency and w["code"] == "MissingPackage" and w["preserved"]
                                   and w["path"] for w in resumed["warnings"]), resumed
                    assert doc == saved and resumed["views"][0]["name"] == "cut", resumed
                    assert c.call("view.attach", **scope)["states"] == {}
                    assert not c.call("state", **scope)["view"]
                else:
                    assert not resumed["warnings"] and doc == saved, (resumed, doc)
            values = sample(c, space, ids, specs, active)
            assert values["raw"]["rgba"] == report["beforeCodecs"]
            reference = report.setdefault("outputs", values)
            assert values == reference, [n for n in values if values[n] != reference[n]]
            record["outputs"] = sha(json.dumps(values, sort_keys=True).encode())
            state = c.call("state", space=space)
            assert state["revision"] == COMPOSITIONS and state["packages"] == pins
            if phase == "installed":
                exported = c.call("env.export", space=space, path=str(copy), includePackages=True)
                assert exported["packages"] == pins and set(disk.packages(copy)) == used
                assert {p.name for p in copy.iterdir()} == {"root.json", "Environments", "Packages"}
            report["phases"].append(record)
            print(phase, c.p.pid, len(installed), record["outputs"], flush=True)
        assert disk.stamp(target) == before
        if phase in ("removed", "restored"):
            assert disk.stamp(profile / "Views") == original
    assert len({report["createPid"], *(r["pid"] for r in report["phases"])}) == 5
    report["unchangedFiles"] = len(before)
    return report


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("请保留 Python 断言")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, required=True)
    parser.add_argument("--host", type=Path)
    parser.add_argument("--plugins", type=Path)
    parser.add_argument("--runtime", type=Path)
    args = parser.parse_args()
    base = args.release.resolve(strict=True)
    sys.path.insert(0, str(base / "SDK"))
    program = args.host or base / "Cutrans 0.49.app/Contents/MacOS/cutrans-headless"
    inputs = args.plugins or base / "Plugins"
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as temp:
        result = run(Path(temp), program.resolve(strict=True), inputs.resolve(strict=True),
                     args.runtime.resolve(strict=True) if args.runtime else None)
    path = Path(os.environ["CUTRANS_PROOF_DIR"]) / "compute41.json"
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print("通过", path)
