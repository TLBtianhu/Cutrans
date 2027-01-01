"""Re-publish author CTIs into a scratch copy of a baseline plugin repository.

Use the current signed runtime with a baseline predating the three author packages.
python3 -B tools/dev_task.py run TASK -- python3 -B tests/distribution/plugin_update.py --baseline-repo "$BASELINE_REPO"
"""
import argparse
from base64 import b64decode
import json
import os
from pathlib import Path
import runpy
import shutil
import tempfile

from eq_flow import mcp, read, refresh, requests, runner, serve, tool, transfer
from ui_install import desktop, verify_install, GUI
import disk
import freeze
from plugins import repository_cli

ROOT = Path(__file__).resolve().parents[2]
UPDATED = ("ct.edit", "ct.singing", "ct.subtitle")
SERVICES = GUI | {"ct.mcp", "ct.png", "ct.wav"}
OLD, NEW = "原有环境", "新建环境"


def catalog(repo):
    index = repository_cli.load(repo)
    rows = {r["name"]: r for r in index["packages"]}
    dependencies = set()

    def include(name):
        if name not in dependencies:
            dependencies.add(name)
            for dep in rows[name]["requires"]:
                include(dep)

    for name in UPDATED:
        include(name)
    pins = {n: rows[n]["digest"] for n in sorted(dependencies)}
    manifests = {n: repository_cli.release_manifest(repo, n, repository_cli.releases(repo, rows[n])[0])
                 for n in UPDATED}
    return index, rows, pins, manifests


def create(call, name):
    call("env.create", environment=name)
    space = call("open", environment=name)["space"]
    # The edit references a silent voice and a caption. Use the same keys in both copies.
    tracks = [{"$id": key, "clips": [{"$id": "clip", "source": source}]} for key, source in
              (("voice", 1), ("titles", 2))]
    for number, (plugin, values) in enumerate((
        ("ct.singing", {}),
        ("ct.subtitle", dict(audio=1, cues=[{"$id": "line", "text": "试映", "start": 0, "end": .8}])),
        ("ct.edit", dict(tracks=tracks)),
    ), 1):
        assert call("create", space=space, plugin=plugin, values=values)["id"] == number
    status = call("env.flush", space=space)
    assert status["revision"] == status["savedRevision"] == 3 and not status["pending"] and not status["error"]
    return space


def inspect(call, space, folder, pins, manifests):
    state = call("state", space=space)
    assert state["revision"] == 3 and state["packages"] == pins, state["packages"]
    assert all(state[k] == v for k, v in disk.read(folder).items())
    active = {m["name"]: m for m in call("plugins", space=space)["plugins"] if m["name"] in UPDATED}
    assert active == manifests, folder.name
    frame = call("observe", space=space, id=3, request=dict(t=.25, signal="both", width=320, height=180,
                                                          rate=48000, frames=1024))
    image, wav = (b64decode(frame[key], validate=True) for key in ("image", "audio"))
    assert image.startswith(b"\x89PNG") and wav[:4] == b"RIFF"
    assert wav[50:54] == b"data" and wav[58:] == bytes(1024 * 8)
    return dict(environment=folder.name, revision=state["revision"], pins=pins,
                manifests={n: freeze.digest(json.dumps(m, sort_keys=True).encode()) for n, m in active.items()},
                image=freeze.digest(image), audio=freeze.digest(wav))


def update_desktop(stage, port, report):
    before = stage / "before.json"
    name = UPDATED[0]
    action = f"download/{name}"
    script = ("id:studio/plugins;id:library/available;live:0.8;id:repository/search;"
              f"type:{name};targets:{before};snap:{stage / 'before.png'};id:{action};live:1.5")
    state, ui = desktop(stage, "after", script, report, port=port)
    button, = [item for item in read(before) if item["id"] == action]
    assert button["available"] and not button["occludedPixels"] and button["action"] == "install", button
    assert state["zone"] == "plugins" and ui["repository/source"]["value"] == report["source"]
    assert ui["download/status"]["value"] == "ready" and ui[action]["action"] == "locate"
    report["windows"]["after"].update(plugin=name, before=button["label"], after=ui[action]["label"],
                                     button=button["visiblePixels"], status=ui["download/status"]["label"])


def verify_update(home, repo, rows, original, dist, hits):
    notes = disk.packages(home)
    assert notes.keys() == original.keys()
    # The installer reads dependency descriptors again, reusing installed objects.
    expected = {"index.json"} | {f"packages/{name}.json" for name in notes.keys() - SERVICES}
    for name in notes:
        if name not in UPDATED:
            assert notes[name] == [original[name]]
            continue
        latest, older = notes[name]
        assert older == original[name]
        release, previous, *_ = repository_cli.releases(repo, rows[name])
        assert previous["digest"] == older["digest"] and latest["release"] == older["release"] + 1
        assert all(latest[key] == release[key] for key in ("release", "digest", "requires"))
        folder = home / "Packages" / name / f"{latest['release']}-{latest['digest'][:8]}"
        repository_cli.verify_receipt(folder, latest, release)
        assert latest["files"] == [{k: f[k] for k in ("path", "size", "sha256")} for f in release["files"]]
        assert (folder / (name + ".cti")).read_bytes() == (dist / name / rows[name]["platform"] / (name + ".cti")).read_bytes()
        for f in release["files"]:
            for part in f["parts"]:
                key = part["object"]
                expected.add(f"objects/{key[:2]}/{key}")
    assert set(hits) == expected, set(hits) ^ expected
    return {n: notes[n] for n in UPDATED}


def exercise(base, dist, work, proof, baseline_repo):
    seal = freeze.check_delivery(base)
    stage, repo = work / "recipient", work / "source"
    apps, home = stage / "Applications", stage / "User"
    old, new = (home / "Environments" / name for name in (OLD, NEW))
    shutil.copytree(base / freeze.app, apps / freeze.app)
    freeze.check_signatures(apps)
    assert not home.exists() and freeze.files(apps / freeze.app) == seal["app"]
    client = runpy.run_path(str(base / "SDK/client.py"))["Client"]
    shutil.copytree(baseline_repo, repo)
    first, rows, pins, previous = catalog(repo)
    report = dict(version=seal["version"], binary=seal["binary"], headless=seal["headless"],
                  windows={}, http={}, initialIndex=freeze.sha(repo / "index.json"))
    with serve(repo, work) as (port, log):
        url = report["source"] = f"http://127.0.0.1:{port}"
        with runner(stage, port) as run:
            assert not disk.packages(home)
            refresh(run, url, first)
            for name in ("ct.mcp", "ct.gui", "ct.png", "ct.wav", *UPDATED):
                transfer(run, url, name)
        installed = pins.keys() | SERVICES
        initial = report["http"]["initial"] = requests(log)
        original = verify_install(repo, rows, home, installed, installed, initial)
        assert read(home / "Settings/sources.json") == url
        with mcp(stage, client) as call:
            baseline = report["before"] = inspect(call, create(call, OLD), old, pins, previous)
        saved, packages = disk.stamp(old), disk.stamp(home / "Packages")
        print(f"空用户已从 {url} 安装 {len(installed)} 个包，原环境已保存", flush=True)

        tool(work, ROOT / "tools/plugins/publish.py", "publish", "--repo", repo, "--dist", dist, "--sdk", base / "SDK", *UPDATED)
        second, next_rows, updated, current = catalog(repo)
        assert rows.keys() == next_rows.keys() and second["serial"] == first["serial"] + 1
        assert {n for n in rows if rows[n] != next_rows[n]} == set(UPDATED)
        assert {n for n in pins if pins[n] != updated[n]} == set(UPDATED)
        # A change to the implementation alone leaves the public schema intact.
        for n in UPDATED:
            archive = dist / n / next_rows[n]["platform"] / (n + ".cti")
            manifest, _ = repository_cli.read_archive(archive)
            assert current[n] == manifest, n
        report["manifestChanged"] = {n: previous[n] != current[n] for n in UPDATED}
        report["updatedIndex"] = freeze.sha(repo / "index.json")
        with mcp(stage, client, port) as call:
            refresh(call, url, second)
            space = call("open", environment=OLD)["space"]
            assert inspect(call, space, old, pins, previous) == baseline
        assert requests(log)[len(initial):] == ["index.json"]
        assert disk.stamp(old) == saved and disk.stamp(home / "Packages") == packages
        update_desktop(stage, port, report)
        gui = requests(log)[len(initial) + 1:]
        report["http"]["desktop"] = gui
        assert {p for p in gui if p.startswith("packages/")} == {
            f"packages/{n}.json" for n in (UPDATED[0], *next_rows[UPDATED[0]]["requires"])}, gui
        assert {n for n, versions in disk.packages(home).items() if len(versions) > 1} == {UPDATED[0]}
        with mcp(stage, client, port) as call:
            space = call("open", environment=OLD)["space"]
            refresh(call, url, second)
            for name in UPDATED[1:]:
                assert transfer(call, url, name, digest=updated[name])["installed"] == 1
            fresh = report["after"] = inspect(call, create(call, NEW), new, updated, current)
            assert inspect(call, space, old, pins, previous) == baseline
            library = call("library")["packages"]
            for name in UPDATED:
                assert [(r["digest"], r["newest"], r["environments"]) for r in library if r["name"] == name] == [
                    (updated[name], True, [NEW]), (pins[name], False, [OLD])]
        hits = requests(log)[len(initial) + 1:]
        report["http"]["mcp"] = hits[len(gui):]
        report["receipts"] = verify_update(home, repo, next_rows, original, dist, hits)
        assert disk.stamp(old) == saved and packages.items() <= disk.stamp(home / "Packages").items()
        assert disk.files(old / "Compositions") == disk.files(new / "Compositions")
        report["identicalCUT"] = freeze.files(old / "Compositions")

    for folder in ("Cache", "Downloads"):
        if (home / folder).exists():
            (home / folder).rename(work / folder)
    durable = {name: disk.stamp(home / name) for name in ("Packages", "Environments")}
    with mcp(stage, client) as call:
        for env, selected, specs, expected in ((new, updated, current, fresh), (old, pins, previous, baseline)):
            space = call("open", environment=env.name)["space"]
            assert inspect(call, space, env, selected, specs) == expected
    assert all(disk.stamp(home / name) == stamp for name, stamp in durable.items())
    assert freeze.files(apps / freeze.app) == seal["app"]
    assert freeze.sha(baseline_repo / "index.json") == report["initialIndex"]
    report["offline"] = dict(serverStopped=True, cacheRemoved=True, reopened=[NEW, OLD], unchangedFiles=True)
    proof.mkdir(exist_ok=True)
    for name in ("before.png", "after.png"):
        shutil.copyfile(stage / name, proof / name)
    freeze.save(proof / "results.json", report)
    print(f"三包两版并存，断网后双环境重开通过，记录见 {proof}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", type=Path, default=freeze.release)
    parser.add_argument("--dist", type=Path, default=ROOT / "plugins/dist")
    parser.add_argument("--baseline-repo", type=Path, help="更新前的仓库快照，省略时用 --dir 旁的插件仓库")
    args = parser.parse_args()
    if not __debug__ or not os.getenv("CUTRANS_SCRATCH_DIR") or not os.getenv("CUTRANS_PROOF_DIR"):
        parser.error("请在托管任务内运行并开启 Python 断言")
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        exercise(args.dir.resolve(), args.dist.resolve(), Path(tmp).resolve(),
                 Path(os.environ["CUTRANS_PROOF_DIR"]) / "plugin-update",
                 (args.baseline_repo or args.dir / "插件仓库").resolve())
