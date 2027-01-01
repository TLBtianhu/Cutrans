"""Exercise the delivered work with the signed desktop and an attached MCP client.

Run with tools/dev_task.py run in a managed task. The only editable environment
is a fresh import inside that task. The CUT round trip always runs last.
"""
import argparse
import base64
from contextlib import contextmanager
from copy import deepcopy
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "tests/system")]
import disk
import freeze
from delivery.signal_av import pcm
from frontends.install import download, native
from works.instances import check_idle, input_sizes
from works.work_grid import SOURCE, TITLE, read, wait_targets

BASE = freeze.release
GUI = BASE / freeze.app / freeze.binary
HOST = BASE / freeze.app / freeze.headless
MAIN = "ct.edit.editor/main"
REQUEST = dict(t=36, width=768, height=432, rate=48000, frames=2000, signal="both")
SEEK = ["id:transport/seek", "chord:cmd+a", "type:36", "key:enter", "move:-5,-5", "live:0.7"]


@contextmanager
def window(work, env, script, ready, result, *, theme="dark", size="1360x820"):
    from client import Client
    path = work / "end.png"
    steps = ["resize:" + size, *script]
    command = [GUI, "--studio", "--environment", TITLE, "--id", "1", "--silent", "--nanoui-" + theme,
               f"--nanoui-snapshot={path}", "--nanoui-script=" + ";".join(steps)]
    with subprocess.Popen(command, env=env, cwd=work, stdout=subprocess.PIPE) as proc:
        try:
            wait_targets(proc, ready)
            link = Client(HOST, mode="attach")
            link.env = env
            with link as c:
                space, = [v["space"] for v in c.call("env.list")["spaces"] if v["environment"] == TITLE]
                yield proc, c, space
                connection = c.process
            assert connection.returncode == 0
            output, _ = proc.communicate(timeout=30)
            assert proc.returncode == 0
            result.update(json.loads(output))
            assert not result["message"] and not result["layoutIssue"], result
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=10)


def desktop_view(c, space):
    view, = [v for v in c.call("view.list", space=space)["views"] if v["id"] == 1]
    assert view["position"] == {"t": 36}, view
    key = dict(space=space, observer=view["observer"], viewId=view["viewId"])
    assert c.call("view.attach", **key)["connections"] >= 2
    return key


def capture(c, space, key=None, hidden=""):
    target = dict(space=space, id=1) if key is None else dict(key, id=1, editor=MAIN)
    reply = c.call("observe", **target, request=REQUEST, delivery=dict(encoding="rgba"), stats=True)
    samples = pcm(reply)
    raw = base64.b64decode(reply["rgba"], validate=True)
    assert len(raw) == REQUEST["width"] * REQUEST["height"] * 4
    assert len(samples) == 8 * REQUEST["frames"]
    if key is not None:
        assert reply["view"]["hidden"] == hidden
        assert reply["targetCount"] == len(reply["targets"])
        paths = {target["key"] for target in reply["targets"]}
        for track in ("picture", "stereo"):
            prefix = "/tracks/@" + track
            assert prefix in paths and any(s.startswith(prefix + "/clips/") for s in paths) == (track != hidden)
        sound = c.call("observe", **target, request=dict(REQUEST, signal="audio"))
        assert pcm(sound) == samples and not sound.get("frame")
        # The timeline itself changes when the editor hides a row's clips.
        raw = raw[:4 * REQUEST["width"] * int(reply["plot"]["y"])]
    if reply.get("frame"):
        assert c.call("frame.release", space=space, frame=reply["frame"])["released"]
    return dict(image=freeze.digest(raw), pcm=freeze.digest(samples), silent=not any(samples))


def rows(path):
    return {item["id"]: item for item in read(path)}


def counters(page, snapshot):
    caption = page["runtime/counters"]["value"]
    # A cancelled consumer can already have built or borrowed the shared item.
    # Compare each event counter independently with the attached MCP reader.
    for label, field in (("累计申请", "requests"), ("创建", "creates"), ("复用", "hits"), ("释放", "destroys")):
        assert re.findall(label + r"\s+(\d+)", caption) == [str(snapshot[field])], (caption, field, snapshot[field])
    cancelled = snapshot["cancelled"]
    assert ("取消申请" in caption) == bool(cancelled), (caption, cancelled)
    if cancelled:
        assert f"取消申请 {cancelled} 次" in caption, (caption, cancelled)
    return caption


def resources(work, env, proof, sizes, theme, size):
    prefix = f"work-resources-{theme}-"
    ready, full, listing, memory, shrunk, empty = [work / (prefix + k + ".json")
                                                 for k in ("ready", "full", "listing", "memory", "shrunk", "empty")]
    shots = [proof / (prefix + k + ".png") for k in ("full", "listing", "memory", "shrunk", "empty")]
    script = [*SEEK, "id:tab/tasks", "id:runtime/resources", "live:0.4", f"targets:{ready}", "live:1.7",
              "move:-5,-5", f"targets:{full}", f"snap:{shots[0]}",
              "id:runtime/instances", "move:-5,-5", "live:0.2", f"targets:{listing}", f"snap:{shots[1]}",
              "id:runtime/memory", "move:-5,-5", "live:0.2", f"targets:{memory}", f"snap:{shots[2]}",
              "id:runtime/overview", "id:runtime/shrink", "move:-5,-5", "live:0.7",
              f"targets:{shrunk}", f"snap:{shots[3]}", "live:1.5",
              "id:runtime/trim", "move:-5,-5", "live:1",
              f"targets:{empty}", f"snap:{shots[4]}", "live:2", "id:runtime/back", "id:tab/stage", "live:0.7"]
    end = {}
    with window(work, env, script, ready, end, theme=theme, size=size) as (proc, c, space):
        key = desktop_view(c, space)
        view = c.call("view.read", **key)
        first = capture(c, space)
        before = c.call("runtime.resources", instances="all")
        check_idle(before, sizes)
        assert before["idle"] == 2 and not before["device"]["streams"]
        wait_targets(proc, shrunk)
        warning = c.call("runtime.resources", instances="all")
        check_idle(warning, sizes)
        assert warning["pressure"]["lastLevel"] == "warning"
        assert warning["idle"] == 2 and warning["creates"] == before["creates"]
        assert warning["bytes"] == before["bytes"] and warning["shrinks"] == before["shrinks"]
        warning_msg = rows(shrunk)["runtime/result"]["label"]
        assert warning_msg == "当前没有可收缩的闲置实例"
        warning_counters = counters(rows(shrunk), warning)
        assert c.call("view.read", **key) == view
        assert capture(c, space) == first
        wait_targets(proc, empty)
        after = c.call("runtime.resources", instances="all")
        check_idle(after, sizes)
        assert not after["idle"] and after["destroys"] == before["creates"]
        assert after["device"]["state"] == "closed" and not after["device"]["streams"]
        assert not c.call("playback.list")["sessions"]
        again = capture(c, space)
        assert first == again and c.call("view.read", **key) == view
        assert c.call("env.status", space=space)["revision"] == 18
    assert (end["route"], end["time"], end["id"], end["revision"]) == ("stage", 36, 1, 18), end
    visible = []
    for count, path, snapshot in ((2, full, before), (0, empty, after)):
        page = rows(path)
        assert all(page["runtime/" + button]["available"] for button in ("trim", "back", "shrink"))
        fields = {k: page["runtime/" + k]["value"] for k in ("summary", "usage", "sources", "device")}
        assert f"闲置 {count}" in fields["summary"] and f"未知 {count} 项" in fields["sources"]
        known = f"{sum(sizes) / 2**20:.1f}MiB" if count else "0B"
        assert f"分配器 {snapshot['managedBytes']}B" in fields["sources"], fields
        assert f"外部已知 {known}" in fields["sources"] and "外部估计 0B" in fields["sources"], fields
        assert "0 路播放" in fields["device"]
        fields["pressure"] = page["runtime/pressure"]["value"]
        assert "系统内存压力" in fields["pressure"] and "进程内存占用" in fields["pressure"]
        fields["counters"] = counters(page, snapshot)
        visible.append(fields)
    msg = rows(empty)["runtime/result"]["label"]
    assert "释放了 2 个实例" in msg
    listed = [r for k, r in rows(listing).items() if k.startswith("runtime/instance/")]
    assert len(listed) == 2
    for item, entry in zip(listed, before["entries"]):
        assert entry["digest"] in item["label"] and "ct.decode" in item["label"]
        assert "未知 1 项" in item["value"] and "共享" in item["value"]
        assert "分配器 40B" in item["value"], item
        assert f"外部已知 {entry['knownBytes'] / 2**20:.1f}MiB" in item["value"], item
    memory_page = rows(memory)
    return dict(style=theme, window=size, before=before, after=after, result=msg, visible=visible,
                warning=warning, warningMessage=warning_msg, warningCounters=warning_counters,
                items=[dict(label=r["label"], usage=r["value"]) for r in listed],
                memory={k: memory_page["runtime/" + k]["value"] for k in ("scratch", "detached", "cache", "output")},
                first=first, again=again, position={"t": end["time"]}, viewUnchanged=True, stageRestored=True,
                shots=[freeze.sha(p) for p in shots])


def monitor(work, env, bundle):
    expected = {"stereo": "声音 · 立体声", "picture": "画面 · 21 章", "": "无"}
    menu = work / "menu.json"
    targets = {key: work / ("selected-" + key + ".json") for key in expected}
    script = [*SEEK, "id:stage/next", "id:view/inspector/more", "live:0.4"]
    for key, path in targets.items():
        script.append("id:view/field/hidden")
        if key == "stereo":
            script.append(f"targets:{menu}")
        script.extend(["id:view/option/hidden/" + key, "live:0.5", f"targets:{path}", "live:3"])
    steps, end = [], {}
    exported = work / "export"
    with window(work, env, script, targets["stereo"], end) as (proc, c, space):
        main = desktop_view(c, space)
        other = dict(space=space, observer="审片", viewId="review")
        c.call("view.create", **other, id=1)
        c.call("view", **other, id=1, editor=MAIN)
        projection = capture(c, space)
        both = capture(c, space, other)
        assert both["pcm"] == projection["pcm"] and not both["silent"]
        for hidden, path in targets.items():
            wait_targets(proc, path)
            actual = capture(c, space, main, hidden)
            assert capture(c, space, other) == both and capture(c, space) == projection
            if hidden == "stereo":
                assert actual["silent"] and actual["image"] == both["image"]
            elif hidden == "picture":
                assert actual["image"] != both["image"] and actual["pcm"] == both["pcm"]
                assert c.call("env.export", space=space, path=str(exported), includePackages=True)["revision"] == 18
            else:
                assert actual == both
            steps.append(dict(hidden=hidden, observed=actual))
    assert end["revision"] == 18 and end["view"] == MAIN
    labels = {k: rows(menu)["view/option/hidden/" + k]["label"] for k in expected}
    assert labels == expected
    selected = [rows(path)["view/field/hidden"]["value"] for path in targets.values()]
    assert selected == list(expected.values()), selected
    unchanged = freeze.files(exported)
    assert unchanged == freeze.files(bundle)
    return dict(settings=REQUEST, steps=steps, selected=selected, menu=labels, projection=projection,
                both=both, unchangedExportFiles=len(unchanged), otherObserverUnchanged=True, actualWorkUnchanged=True)


def cut(work, env, proof, folder):
    from client import Client
    file = folder / "Compositions/1.cut"
    original = read(file)
    first = freeze.files(folder)
    assert read(folder / "environment.json")["revision"] == 18
    edited = deepcopy(original)
    track, = [r for r in edited["values"]["tracks"] if r["$id"] == "picture"]
    target, = [row for row in track["clips"] if row["$id"] == "c05_f0708"]
    old = target["name"]
    target["name"] += " · 校对"
    expected = target["name"]
    report = dict(path="/tracks/@picture/clips/@c05_f0708/name", before=old, modified=expected, deliveryRevision=18,
                  cutSha=dict(original=freeze.sha(file)), processes=[])

    def check(c, space, label, revision, document):
        entry = c.call("read", space=space, id=1)
        assert entry["value"] == document["values"] and entry["revision"] == revision
        status = c.call("env.flush", space=space)
        assert status["revision"] == status["savedRevision"] == revision and not status["pending"] and not status["error"]
        assert read(file) == document
        report[label + "Revision"] = revision
        report["cutSha"][label] = freeze.sha(file)
        now = freeze.files(folder)
        assert now.keys() == first.keys()
        changed = sorted(k for k, h in now.items() if first[k] != h)
        assert set(changed) <= {"Compositions/1.cut", "environment.json"}
        if label == "desktop":
            report["changed"] = changed

    text = json.dumps(edited["values"], ensure_ascii=False, separators=(",", ":"))
    assert ";" not in text
    ready, shot = work / "commit.json", proof / "cut-restored.png"
    script = ["live:0.5", "id:tab/cut", "id:cut/text", "chord:cmd+a", "type:" + text, "id:cut/commit",
              "live:0.6", f"targets:{ready}", "live:3", "id:cut/reload", "move:-5,-5", "live:0.5", f"snap:{shot}"]
    end = {}
    with window(work, env, script, ready, end) as (proc, c, space):
        report["processes"].extend([proc.pid, c.process.pid])
        check(c, space, "desktop", 19, edited)
        c.call("undo", space=space, revision=19)
        check(c, space, "undo", 20, original)
    assert end["revision"] == 20 and end["route"] == "cut"
    assert json.loads(rows(ready)["cut/text"]["value"]) == edited["values"]
    report["shot"] = freeze.sha(shot)
    link = Client(HOST, mode="isolated")
    link.env = env

    @contextmanager
    def reopened():
        with link as c:
            proc = c.process
            report["processes"].append(proc.pid)
            yield c, c.call("open", environment=TITLE)["space"]
        assert proc.returncode == 0

    with reopened() as (c, space):
        check(c, space, "reopen", 20, original)
    # Edit exactly one name in the closed file. While the environment is open,
    # the only writer must remain its runtime.
    content = file.read_text()
    assert content.count(old) == 1
    file.write_text(content.replace(old, expected))
    report["cutSha"]["manual"] = freeze.sha(file)
    with reopened() as (c, space):
        check(c, space, "externalEdit", 21, edited)
        c.call("write", space=space, id=1, revision=21, values=original["values"])
        check(c, space, "write", 22, original)
    with reopened() as (c, space):
        check(c, space, "finalReopen", 22, original)
    assert len(set(report["processes"])) == 5
    assert report["cutSha"]["original"] == report["cutSha"]["undo"] == report["cutSha"]["reopen"]

    def ordered(doc):
        return json.dumps(doc, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()

    assert ordered(original) == ordered(read(file))
    return dict(report, assetsUnchanged=True, originalAndFinalSameValues=freeze.digest(ordered(original)),
                byteIdenticalAfterUndo=True, finalObjectOrderChanged=freeze.sha(file) != first["Compositions/1.cut"])


def run(work, proof, bundle, cases):
    seal = freeze.check_delivery(BASE)
    sys.path.insert(0, str(BASE / "SDK"))
    profile = work / "recipient"
    env = {k: v for k, v in os.environ.items() if not k.startswith("CUTRANS_")}
    env.update(HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/",
               CUTRANS_HOME=str(profile), CUTRANS_SOURCE=str(BASE / "插件仓库"))
    with native(HOST, env) as call:
        assert not call("plugins")["plugins"]
        for name in ("ct.mcp", "ct.gui", "ct.wav"):
            download(call, plugin=name)
        call("env.import", environment=TITLE, path=str(bundle))
        download(call, plugin="ct.edit.editor")
    folder = profile / "Environments" / TITLE
    original = disk.stamp(folder)
    doc = read(folder / "environment.json")
    assert doc["revision"] == 18
    info = dict(version=seal["version"], desktop=seal["binary"], headless=seal["headless"], sdk=seal["archive"])
    if "resources" in cases:
        sizes = input_sizes(folder, doc)
        passes = [resources(work, env, proof, sizes, theme, size)
                  for theme, size in (("dark", "1280x820"), ("light", "720x570"))]
        assert passes[0]["first"] == passes[1]["first"]
        freeze.save(proof / "work-resources.json", dict(info, revision=18, passes=passes))
        print("深浅界面与两份解码索引回收通过", flush=True)
    if "monitor" in cases:
        result = monitor(work, env, bundle)
        freeze.save(proof / "edit-monitor-work.json", dict(info, revision=18, **result))
        print("屏蔽、其他观察者与独立导出通过", flush=True)
    assert original == disk.stamp(folder)
    if "cut" in cases:
        result = cut(work, env, proof, folder)
        freeze.save(proof / "cut-text.json", dict(info, **result))
        print("桌面、MCP、离线 CUT 与重开通过", flush=True)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("请保留 Python 断言")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, default=SOURCE)
    parser.add_argument("--case", action="append", choices=["resources", "monitor", "cut"])
    args = parser.parse_args()
    source = args.bundle.resolve(strict=True)
    mark = disk.stamp(source)
    try:
        with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as temp:
            run(Path(temp), Path(os.environ["CUTRANS_PROOF_DIR"]), source, args.case or ("resources", "monitor", "cut"))
    finally:
        assert disk.stamp(source) == mark
