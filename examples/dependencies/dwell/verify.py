"""以公开 SDK 打包，在独立空用户上操作桌面及三条附着连接。"""
from copy import deepcopy
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sdk = Path(sys.argv[1]).resolve()
here = Path(__file__).resolve().parent
proof = Path(os.environ["CUTRANS_PROOF_DIR"])
program = sdk.parent / "Cutrans 0.46.app/Contents/MacOS/cutrans"
sys.path.insert(0, str(sdk))
from client import install_services, Client, ToolError

env = "雨天试片"
plugin = "booth.dwell"


def setup(scratch):
    package = scratch / (plugin + ".cti")
    subprocess.run([sys.executable, "-B", sdk / "pack.py", here, package], check=True)
    install_services(program, os.environ['CUTRANS_HOME'], sdk.parent / "Plugins")
    with Client(program, mode="isolated") as c:
        c.call("install", path=str(package))
        c.call("env.create", environment=env)
        s = c.call("open", environment=env)["space"]
        cid = c.call("create", space=s, plugin=plugin, values={"cue": "rain"})["id"]
        snap = c.call("read", space=s, id=cid)
        save = c.call("env.flush", space=s)
        assert save["savedRevision"] == snap["revision"]
        assert c.call("observe", space=s, id=cid)["value"]["dwell"] == 0
    return cid, snap, hashlib.sha256(package.read_bytes()).hexdigest()


def desktop(scratch, steps):
    return [program, "--studio", "--silent", "--environment", env,
            "--nanoui-light", f"--nanoui-snapshot={scratch}/last.png",
            "--nanoui-script=" + ";".join(steps)]


def steps_for(scratch, cid, snap):
    cut = deepcopy(snap["value"])
    cut["cards"][0], cut["cards"][1] = cut["cards"][1], cut["cards"][0]
    cut["cards"][0]["line"] = "远处的湖面起了雾"
    # 1200 × 860 的浅色主题窗口中，文本框位置见 targets 的 cut/text。
    return [
        "resize:1200x860", f"id:composition/{cid}", "id:tab/inspector",
        "id:action/measure", "live:0.08", "id:list/down/cards",
        f"snap:{proof}/01-reorder.png", "id:tab/cut", "id:cut/text",
        "down:256,160", "move:1178,798", "up",
        "type:" + json.dumps(cut, ensure_ascii=False, indent=2),
        f"targets:{scratch}/draft", "live:0.9", "id:cut/commit",
        f"targets:{scratch}/applied", "live:0.16", "id:cut/reload",
        f"snap:{proof}/02-cut.png", "id:tab/tasks", "live:2.2",
        "id:tab/inspector", "live:0.15", f"snap:{proof}/03-adopt.png",
        f"targets:{scratch}/second", "live:0.8", "id:option/cards/@rain/mode/fixed",
        f"targets:{scratch}/switched", "id:tab/tasks", "live:1.9",
        f"snap:{proof}/04-stale.png", f"targets:{scratch}/matrix", "live:4.5",
    ]


def until(fn):
    stop = time.monotonic() + 12
    while time.monotonic() < stop:
        value = fn()
        if value:
            return value
        time.sleep(0.01)
    raise TimeoutError(fn)


def targets(scratch, name):
    path = scratch / name
    def load():
        try:
            return {item["id"]: item for item in json.loads(path.read_text())}
        except (FileNotFoundError, json.JSONDecodeError):
            return None
    return until(load)


def card(snap, key="rain"):
    return next(row for row in snap["value"]["cards"] if row["$id"] == key)


def exercise(scratch, cid, a, b, c, report):
    def space(client):
        return next(s["space"] for s in client.call("env.list")["spaces"] if s["environment"] == env)
    s = space(a)
    assert s == space(b) == space(c)
    ref = dict(space=s, id=cid)

    def read():
        return c.call("read", **ref)

    def patch(*pairs):
        base = b.call("read", **ref)
        result = b.call("patch", **ref, revision=base["revision"],
                        patches=[dict(op="replace", path=path, value=value) for path, value in pairs])
        snap = read()
        assert snap["revision"] == result["revision"] > base["revision"], (base, result, snap)
        return snap

    def begin(delay=0):
        before = a.call("read", **ref)
        job = a.call("job.start", **ref, name="measure", args={"delay": delay}, revision=before["revision"])
        return dict(space=s, job=job["job"])

    def status(job):
        return a.call("job.status", **job)

    def await_running(job):
        def running():
            info = status(job)
            assert info["status"] in ("queued", "running"), info
            return info["status"] == "running" and info["progress"] > 0
        until(running)

    def ready(job):
        def done():
            info = status(job)
            return info if info["status"] not in ("queued", "running") else None
        info = until(done)
        assert info["status"] == "ready", info
        return info

    def record(name, **fields):
        print(name, fields, flush=True)
        report["tests"].append(dict(test=name, **fields))

    def reject(job, case, path):
        snap = read()
        info = ready(job)
        assert info["stale"] and path in info["staleReason"], info
        errors = {}
        for op in ("job.observe", "job.commit"):
            try:
                a.call(op, **job)
            except ToolError as e:
                errors[op] = e.payload["err"]
            else:
                raise AssertionError(f"{case} unexpectedly accepted by {op}")
        assert set(errors.values()) == {"StaleJob"}, errors
        assert read() == snap
        record(case, reason=info["staleReason"], errors=errors, revision=snap["revision"])

    def preview(job, expected):
        info = ready(job)
        assert not info["stale"], info
        value = a.call("job.observe", **job)["value"]
        assert value["key"] == "rain" and value["dwell"] == expected, value
        return value

    def adopt(job, expected):
        value = preview(job, expected)
        before = read()
        current = c.call("observe", **ref)["value"]
        assert current["dwell"] != expected
        committed = a.call("job.commit", **job)
        after = read()
        assert after["revision"] == committed["revision"] > before["revision"]
        card(before)["dwell"] = expected
        assert after["value"] == before["value"]
        assert c.call("observe", **ref)["value"] == value
        return after

    # 桌面发起，CUT 留草稿，乙修改同一行未用的分支，丙在慢回调内读回。
    first, = a.call("job.list", space=s)["jobs"]
    job = dict(space=s, job=first["job"])
    assert status(job)["status"] == "running", first
    original = read()
    assert [r["$id"] for r in original["value"]["cards"]] == ["lake", "rain", "skip"]
    assert card(original, "lake")["line"] == "远处的湖面"
    changed = patch(("/cards/@rain/fixed", 3456))
    read_ns = time.time_ns()
    assert card(changed)["fixed"] == 3456
    targets(scratch, "applied")
    cut = read()
    cut_ns = time.time_ns()
    assert card(cut, "lake")["line"] == "远处的湖面起了雾", cut
    assert card(cut)["fixed"] == 3456 and cut["revision"] > changed["revision"]
    saved = adopt(job, 1200)
    record("按键重排、未用分支和 CUT 草稿合并", base=first["baseRevision"],
           gui=original["revision"], mcp=changed["revision"], cut=cut["revision"],
           saved=saved["revision"], dwell=card(saved)["dwell"], read_ns=read_ns, cut_ns=cut_ns)

    # MCP 发起，桌面改变输入，丙读回。切换后固定时长变成计算前提。
    after = targets(scratch, "second")
    assert after["field/cards/@rain/dwell"]["value"] == "1200 ms", after.get("field/cards/@rain/dwell")
    job = begin(1400)
    await_running(job)
    targets(scratch, "switched")
    switched = read()
    switch_ns = time.time_ns()
    assert card(switched)["mode"] == "fixed"
    record("GUI 切到手动", revision=switched["revision"], read_ns=switch_ns)
    reject(job, "运行中切换分支", "/cards/@rain/mode")
    targets(scratch, "matrix")

    job = begin(500)
    await_running(job)
    altered = patch(("/speed", 8), ("/cards/@rain/line", "新雨过后"))
    manual_ns = time.time_ns()
    assert card(altered)["line"] == "新雨过后" and altered["value"]["speed"] == 8
    saved = adopt(job, 3456)
    record("手动分支忽略字幕文字和阅读速度", revision=saved["revision"],
           dwell=card(saved)["dwell"], read_ns=manual_ns)

    patch(("/cards/@rain/fixed", 4100))
    job = begin(500)
    await_running(job)
    related = patch(("/cards/@rain/fixed", 4200))
    related_ns = time.time_ns()
    assert card(related)["fixed"] == 4200
    record("手动分支修改指定时长", revision=related["revision"], read_ns=related_ns)
    reject(job, "原本可改的指定时长现在影响结果", "/cards/@rain/fixed")
    a.call("undo", space=s, revision=related["revision"])
    preview(job, 4100)
    patch(("/cards/@rain/dwell", 999))
    reject(job, "预览后写入同一目标字段", "/cards/@rain/dwell")
    a.call("job.discard", **job)

    patch(("/cards/@rain/mode", "auto"))
    job = begin()
    preview(job, 500)
    patch(("/cue", "skip"))
    reject(job, "改指另一条字幕", "/cue")
    a.call("job.discard", **job)

    # 空 cue 启用 selectKeys。未入选行移动、评分变动但仍入选都可合并。
    snap = read()
    rows = [card(snap, key) for key in ("rain", "lake", "skip")]
    patch(("/cue", ""), ("/cards", rows))
    job = begin()
    preview(job, 500)
    rows = [rows[2], rows[0], rows[1]]
    patch(("/cards", rows), ("/cards/@rain/stars", 2))
    preview(job, 500)
    record("未入选行换序且已入选行加星", revision=read()["revision"])
    patch(("/cards/@skip/stars", 1))
    reject(job, "新行入选", "/cards")
    before = read()
    a.call("undo", space=s, revision=before["revision"])
    preview(job, 500)
    current = read()
    patch(("/cards", [card(current, key) for key in ("skip", "lake", "rain")]))
    reject(job, "入选行相对顺序改变", "/cards")
    a.call("undo", space=s, revision=read()["revision"])
    saved = adopt(job, 500)
    status_saved = c.call("env.flush", space=s)
    assert status_saved["savedRevision"] == status_saved["revision"] == saved["revision"]
    record("撤销后再次采纳", revision=saved["revision"], dwell=card(saved)["dwell"])
    # 在同一桌面开另一个空间，关闭正在运算的任务，再从另一条连接重开。
    extra = "临时校样"
    a.call("env.create", environment=extra)
    old = a.call("open", environment=extra)["space"]
    target = a.call("create", space=old, plugin=plugin)["id"]
    original = c.call("read", space=old, id=target)
    task = a.call("job.start", space=old, id=target, name="measure", args={"delay": 500},
                  revision=original["revision"])["job"]
    await_running(dict(job=task, space=old))
    b.call("close", space=old)
    new = c.call("open", environment=extra)["space"]
    assert old != new
    time.sleep(0.65)
    assert c.call("job.list", space=new)["jobs"] == []
    errors = {}
    for op in ("job.observe", "job.commit"):
        try:
            a.call(op, space=new, job=task)
        except ToolError as e:
            errors[op] = e.payload["err"]
        else:
            raise AssertionError("旧空间任务不应可用")
    assert set(errors.values()) == {"MissingJob"}, errors
    assert c.call("read", space=new, id=target) == original
    record("关闭正在计算的空间后重开", old=old, new=new, errors=errors)
    c.call("close", space=new)
    return saved


def run(scratch):
    os.environ["CUTRANS_HOME"] = str(scratch / "user")
    os.environ.pop("CUTRANS_RUNTIME", None)
    cid, snap, package_hash = setup(scratch)
    report = {"plugin": plugin, "packageSHA256": package_hash, "release": sdk.parent.name,
              "programSHA256": hashlib.sha256(program.read_bytes()).hexdigest(), "tests": []}
    proc = subprocess.Popen(desktop(scratch, steps_for(scratch, cid, snap)),
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        draft = targets(scratch, "draft")
        assert json.loads(draft["cut/text"]["value"])["cards"][0]["line"] == "远处的湖面起了雾"
        with Client(program, mode="attach") as a, Client(program, mode="attach") as b, Client(program, mode="attach") as c:
            final = exercise(scratch, cid, a, b, c, report)
    finally:
        try:
            out, log = proc.communicate(timeout=16)
        except subprocess.TimeoutExpired:
            proc.kill()
            out, log = proc.communicate()
            raise
        print(log, out[:250])
    assert proc.returncode == 0 and json.loads(out)["revision"] == final["revision"]
    intervals = re.findall(r"booth begin (\d+)\s+booth end (\d+)", log)
    timed = [r for r in report["tests"] if "read_ns" in r]
    assert len(intervals) == len(timed) == 4
    for row, (begin, end) in zip(timed, intervals):
        row.update(begin_ns=int(begin), end_ns=int(end))
        assert int(begin) < row["read_ns"] <= row.get("cut_ns", row["read_ns"]) < int(end), row
    with Client(program, mode="isolated") as c:
        s = c.call("open", environment=env)["space"]
        assert c.call("read", space=s, id=cid) == final
        report["reopen"] = c.call("observe", space=s, id=cid)["value"]
        assert report["reopen"] == {"key": "rain", "line": "新雨过后", "dwell": 500}
    # 重启后另用窄窗口和深色主题核对同一份作品。
    steps = ["resize:850x690", f"id:composition/{cid}", "id:tab/inspector", "id:row/cards/@rain",
             f"targets:{scratch}/narrow", f"snap:{proof}/05-reopen.png"]
    cmd = desktop(scratch, steps)
    cmd[cmd.index("--nanoui-light")] = "--nanoui-dark"
    narrow = subprocess.run(cmd, timeout=15, check=True, text=True, capture_output=True)
    assert json.loads(narrow.stdout)["revision"] == final["revision"]
    shown = targets(scratch, "narrow")
    assert shown["field/cards/@rain/dwell"]["value"] == "500 ms"
    (proof / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as temp:
        run(Path(temp))
