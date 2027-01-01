"""使用发行 SDK 及同一套应用运行，所有测试数据随临时目录回收。"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import copy
import json
from math import ceil
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

SOURCE = Path(__file__).resolve().parent
SDK = Path(sys.argv[1]).resolve()
APP = SDK.parent / "Cutrans 0.46.app/Contents/MacOS/cutrans"
sys.path.insert(0, str(SDK))
from client import install_services, Client, ToolError

ENV = "文具仓"
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])
SCRATCH = Path(os.environ["CUTRANS_SCRATCH_DIR"])


def prepare(tmp):
    os.environ.update(TMPDIR=str(tmp), HOME=str(tmp), CUTRANS_HOME=str(tmp / "TestUser"))
    package = tmp / "rack.refill.cti"
    for dest in ["--check", str(package)]:
        subprocess.run([sys.executable, "-B", SDK / "pack.py", SOURCE, dest], check=True, cwd=tmp)
    install_services(APP, os.environ['CUTRANS_HOME'], SDK.parent / "Plugins")
    with Client(APP, mode="isolated") as c:
        c.call("install", path=str(package))
        c.call("env.create", environment=ENV)
        space = c.call("open", environment=ENV)["space"]
        values = {"bins": [
            {"$id": "east", "name": "东架 · 方格本", "stock": 7},
            {"$id": "west", "name": "西架 · 方格本", "stock": 32, "policy": "cover"},
            {"$id": "south", "name": "南架 · 文件夹", "stock": 100},
        ]}
        item = c.call("create", plugin="rack.refill", title="周一补货", space=space, values=values)
        ref = dict(id=item["id"], space=space)
        baseline = snapshot(c, ref)
        assert [r["suggested"] for r in projection(c, ref, baseline)] == [6, 4, 0]
        flush(c, ref)
        return item["id"]


@contextmanager
def desktop(tmp, stage, steps, dark=False):
    log = tmp / f"{stage}.log"
    args = [APP, "--studio", "--silent", "--environment", ENV,
            *(["--nanoui-dark"] if dark else []),
            "--nanoui-snapshot=" + str(tmp / f"{stage}.png"),
            "--nanoui-script=" + ";".join(steps)]
    with log.open("wb") as stream, subprocess.Popen(
            args, stdout=stream, stderr=subprocess.STDOUT, cwd=tmp) as proc:
        try:
            yield proc, log
            assert proc.wait(timeout=30) == 0
        except BaseException:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            print(log.read_text()[-3000:])
            raise


def until(proc, ready):
    deadline = time.monotonic() + 10
    while not ready():
        assert proc.poll() is None and time.monotonic() < deadline, "等候窗口或慢动作超时"
        time.sleep(0.005)


def attached():
    return Client(APP, mode="attach")


def space_of(c):
    spaces = [s["space"] for s in c.call("env.list")["spaces"] if s["environment"] == ENV]
    assert len(spaces) == 1
    return spaces[0]


def snapshot(c, ref):
    row = c.call("read", **ref)
    return dict(revision=row["revision"], value=row["value"])


def projection(c, ref, now):
    obs = c.call("observe", **ref, revision=now["revision"])
    assert obs["format"] == "rack.boxes"
    checks = []
    for r in now["value"]["bins"]:
        need = r["days"] * r["daily"] if r["policy"] == "cover" else r["target"]
        checks.append(dict(bin=r["$id"], planned=r["boxes"],
                           suggested=ceil(max(0, need - r["stock"]) / r["pack"])))
    assert obs["value"] == checks, obs
    return checks


def flush(c, ref):
    status = c.call("env.flush", space=ref["space"])
    assert not status["pending"] and not status["error"] and status["revision"] == status["savedRevision"]
    return status["revision"]


def reopen(ident):
    with Client(APP, mode="isolated") as c:
        ref = dict(id=ident, space=c.call("open", environment=ENV)["space"])
        state = snapshot(c, ref)
        projection(c, ref, state)
        return state


def row(values, key="east"):
    return next(b for b in values["bins"] if b["$id"] == key)


def edit(c, ref, before, *, swap=False, east=None, west=None):
    changed = copy.deepcopy(before["value"])
    if swap:
        bins = changed["bins"]
        bins[:2] = bins[1::-1]
    row(changed).update(east or {})
    row(changed, "west").update(west or {})
    reply = c.call("write", **ref, revision=before["revision"], values=changed)
    assert reply["revision"] == before["revision"] + 1
    return dict(revision=reply["revision"], value=changed)


def targets(path):
    return {t["id"]: t for t in json.loads(path.read_text())}


def window_status(log):
    return json.loads(log.read_text().splitlines()[-1])


def gui_fields(tmp, ident):
    a, b, started = [tmp / n for n in ("fixed.json", "cover.json", "typing.json")]
    steps = ["resize:1000x720", f"id:composition/{ident}", "id:tab/inspector", "id:row/bins/@east",
             f"targets:{a}", f"snap:{tmp}/fixed.png",
             "id:option/bins/@east/policy/cover", "id:field/bins/@east/daily", "chord:cmd+a",
             "type:22", "key:enter", f"targets:{b}", f"snap:{tmp}/cover.png",
             "id:option/bins/@east/policy/fixed", "id:field/bins/@east/stock",
             "chord:cmd+a", "type:11", f"targets:{started}", "live:1.5", "key:enter"]
    with desktop(tmp, "stock", steps) as (proc, log):
        until(proc, started.exists)
        with attached() as b_client, attached() as c:
            ref = dict(space=space_of(b_client), id=ident)
            assert space_of(c) == ref["space"]
            before = snapshot(c, ref)
            assert row(before["value"])["policy"] == "fixed"
            assert row(before["value"])["daily"] == 22 and row(before["value"])["stock"] == 7
            mid = edit(b_client, ref, before, swap=True, west=dict(note="复核西架"))
            assert snapshot(c, ref) == mid
    status = window_status(log)
    assert status["selection"] == ["east"] and status["revision"] == mid["revision"] + 1
    expected = copy.deepcopy(mid["value"])
    row(expected)["stock"] = 11
    assert reopen(ident) == dict(value=expected, revision=status["revision"])
    branch = {"field/bins/@east/" + k for k in ("target", "daily", "days")}
    assert branch.intersection(targets(a)) == {"field/bins/@east/target"}
    assert branch.intersection(targets(b)) == {"field/bins/@east/daily", "field/bins/@east/days"}
    return dict(revision=status["revision"], order=[b["$id"] for b in expected["bins"]],
                selected=status["selection"], stock=row(expected)["stock"], hiddenDaily=row(expected)["daily"])


def cut(tmp, ident, conflict):
    stage = "cut_conflict" if conflict else "cut_merge"
    initial = reopen(ident)
    draft = copy.deepcopy(initial["value"])
    row(draft)["note"] = "待核对草稿" if conflict else "已盘点东架"
    text = json.dumps(draft, ensure_ascii=False, separators=(",", ":"))
    started = tmp / f"{stage}_ready.json"
    steps = ["resize:1050x760", f"id:composition/{ident}", "id:tab/cut", "id:cut/text",
             "chord:cmd+a", "type:" + text, f"targets:{started}", "live:1.2", "id:cut/commit",
             f"targets:{tmp}/{stage}.json", "live:0.1"]
    with desktop(tmp, stage, steps, dark=True) as (proc, log):
        until(proc, started.exists)
        with attached() as b, attached() as c:
            ref = dict(space=space_of(b), id=ident)
            assert space_of(c) == ref["space"]
            before = snapshot(c, ref)
            assert before == initial
            if conflict:
                mid = edit(b, ref, before, east=dict(note="另一人已入库"))
            else:
                mid = edit(b, ref, before, swap=True, west=dict(stock=34))
            assert snapshot(c, ref) == mid
    after = reopen(ident)
    text_value = targets(tmp / f"{stage}.json")["cut/text"]["value"]
    assert after["revision"] == window_status(log)["revision"]
    if conflict:
        assert text_value == text and after == mid
    else:
        expected = copy.deepcopy(mid["value"])
        row(expected)["note"] = row(draft)["note"]
        assert json.loads(text_value) == expected
        assert after == dict(revision=mid["revision"] + 1, value=expected)
    return dict(revision=after["revision"], editedNote=row(draft)["note"],
                savedNote=row(after["value"])["note"], keptDraft=conflict)


def callback_marks(log):
    return [(phase, key, int(ns)) for phase, key, ns in
            re.findall(r"rack82 (entered|leaving) (\w+) ([0-9]+)", log.read_text())]


def timing(log, n, key, start, end):
    begin, finish = callback_marks(log)[n:n+2]
    assert begin[:2] == ("entered", key) and finish[:2] == ("leaving", key)
    assert begin[2] < start <= end < finish[2], (begin, start, end, finish)
    return dict(enteredNs=begin[2], editStartedNs=start, readBackNs=end, leavingNs=finish[2],
                writeAndReadMs=round((end-start) / 1e6, 3))


def slow(tmp, ident):
    ready = tmp / "slow.json"
    steps = ["resize:840x600", f"id:composition/{ident}", "id:tab/inspector",
             "id:row/bins/@east", f"targets:{ready}", "live:11",
             f"snap:{tmp}/inspect.png", "id:row/bins/@east", f"targets:{tmp}/restored.json"]
    cases = []
    with desktop(tmp, "narrow", steps, dark=True) as (proc, log):
        until(proc, ready.exists)
        with attached() as a, attached() as b, attached() as c, ThreadPoolExecutor(1) as pool:
            ref = dict(space=space_of(a), id=ident)
            assert ref["space"] == space_of(b) == space_of(c)

            def race(label, expected, path=None, action="adopt", delete=False, **changes):
                old = snapshot(a, ref)
                key = "east" if action == "adopt" else old["value"]["bins"][0]["$id"]
                args = dict(bin=key) if action == "adopt" else {}
                n = len(callback_marks(log))
                work = pool.submit(a.call, "action", **ref, revision=old["revision"], name=action, args=args)
                until(proc, lambda: len(callback_marks(log)) > n or work.done())
                start = time.time_ns()
                if delete:
                    removed = copy.deepcopy(old["value"])
                    removed["bins"].remove(row(removed))
                    b.call("patch", **ref, revision=old["revision"],
                           patches=[dict(op="remove", path="/bins/@east")])
                    mid = dict(revision=old["revision"] + 1, value=removed)
                else:
                    mid = edit(b, ref, old, **changes)
                observed = snapshot(c, ref)
                end = time.time_ns()
                assert observed == mid and not work.done(), (label, observed)
                try:
                    reply = work.result(timeout=4)
                    outcome = "ok"
                except ToolError as exc:
                    reply = exc.payload
                    outcome = reply["err"]
                times = timing(log, n, key, start, end)
                final = snapshot(c, ref)
                print(label, outcome, path or "", times["writeAndReadMs"], flush=True)
                assert outcome == expected, (label, reply)
                plan = projection(c, ref, final)
                if outcome == "ok":
                    assert reply["revision"] == mid["revision"] + 1
                    adopted = copy.deepcopy(mid["value"])
                    proposal = next(r["suggested"] for r in plan if r["bin"] == key)
                    row(adopted, key)["boxes"] = proposal
                    assert final == dict(revision=reply["revision"], value=adopted)
                else:
                    assert path in reply["message"] and final == mid, reply
                cases.append(dict(case=label, action=action, key=key, result=outcome, errorPath=path, **times,
                                  change=changes if not delete else "delete east",
                                  revisions=[old["revision"], mid["revision"], final["revision"]],
                                  orderDuring=[r["$id"] for r in observed["value"]["bins"]],
                                  plan=plan))
                if delete:
                    c.call("undo", space=ref["space"], revision=final["revision"])
                    assert snapshot(b, ref)["value"] == old["value"]

            race("按键换序，修改同货位隐藏字段及其他货位", "ok",
                 swap=True, east=dict(daily=26), west=dict(stock=39))
            race("按位置换序", "StaleInput", "/bins/0", action="first", swap=True)
            edit(b, ref, snapshot(b, ref), east=dict(boxes=0))
            race("目标库存参与计算", "StaleInput", "/bins/@east/target", east=dict(target=96))
            race("策略本身参与计算", "StaleInput", "/bins/@east/policy", east=dict(policy="cover"))
            race("按天备货时日均出库参与计算", "StaleInput", "/bins/@east/daily", east=dict(daily=31))
            race("按天备货时修改隐藏的目标库存", "ok", east=dict(target=120))
            edit(b, ref, snapshot(b, ref), east=dict(boxes=0))
            race("两人写计划箱数", "Conflict", "/bins/@east/boxes", east=dict(boxes=9))
            race("计算中删除货位", "StaleInput", "/bins/@east", delete=True)
            final = snapshot(c, ref)
            assert flush(c, ref) == final["revision"]
    assert reopen(ident) == final
    assert targets(tmp / "restored.json")["row/bins/@east"]["selected"]
    return cases


def gui_action(tmp, ident):
    ready = tmp / "action.json"
    steps = ["resize:1000x720", f"id:composition/{ident}", "id:tab/inspector",
             "id:row/bins/@east", f"targets:{ready}", "live:1", "id:action/first", "live:2"]
    with desktop(tmp, "adopt", steps) as (proc, log):
        until(proc, ready.exists)
        with attached() as b, attached() as c:
            ref = dict(space=space_of(b), id=ident)
            assert ref["space"] == space_of(c)
            before = snapshot(c, ref)
            until(proc, lambda: callback_marks(log))
            start = time.time_ns()
            mid = edit(b, ref, before, west=dict(note="已复核西架"))
            observed = snapshot(c, ref)
            end = time.time_ns()
            assert observed == mid
            until(proc, lambda: snapshot(c, ref)["revision"] == mid["revision"] + 1)
            assert flush(c, ref) == mid["revision"] + 1
    times = timing(log, 0, "east", start, end)
    final = reopen(ident)
    expected = copy.deepcopy(mid["value"])
    row(expected)["boxes"] = 12
    assert final == dict(revision=mid["revision"] + 1, value=expected), final
    return dict(case="GUI 采纳首行，MCP 更新西架", **times,
                revisions=[before["revision"], mid["revision"], final["revision"]],
                boxes=row(final["value"])["boxes"])


def cut_during_action(tmp, ident):
    initial = reopen(ident)
    draft = copy.deepcopy(initial["value"])
    row(draft, "west")["note"] = "西架午后签收"
    text = json.dumps(draft, ensure_ascii=False, separators=(",", ":"))
    ready = tmp / "during.json"
    committed = tmp / "submitted.json"
    steps = ["resize:1050x760", f"id:composition/{ident}", "id:tab/cut", "id:cut/text",
             "chord:cmd+a", "type:" + text, f"targets:{ready}", "live:0.6",
             "id:cut/commit", f"targets:{committed}", "live:1.6"]
    with desktop(tmp, "during", steps, dark=True) as (proc, log):
        until(proc, ready.exists)
        with attached() as a, attached() as c, ThreadPoolExecutor(1) as pool:
            ref = dict(space=space_of(a), id=ident)
            assert space_of(c) == ref["space"] and snapshot(c, ref) == initial
            work = pool.submit(a.call, "action", **ref, revision=initial["revision"],
                               name="adopt", args=dict(bin="west"))
            until(proc, lambda: callback_marks(log))
            assert snapshot(c, ref) == initial
            until(proc, committed.exists)
            mid = snapshot(c, ref)
            read_back = time.time_ns()
            assert mid == dict(revision=initial["revision"] + 1, value=draft)
            assert work.result(timeout=3)["revision"] == mid["revision"] + 1
            begin, end = callback_marks(log)
            assert begin[:2] == ("entered", "west") and end[:2] == ("leaving", "west")
            assert begin[2] < read_back < end[2]
            assert flush(c, ref) == mid["revision"] + 1
    final = reopen(ident)
    row(draft, "west")["boxes"] = 3
    assert final == dict(revision=mid["revision"] + 1, value=draft)
    return dict(case="MCP 采纳西架，CUT 提交同一行备注，另一连接读回", enteredNs=begin[2],
                readBackNs=read_back, leavingNs=end[2], boxes=row(final["value"], "west")["boxes"],
                revisions=[initial["revision"], mid["revision"], final["revision"]])


def main(tmp):
    ident = prepare(tmp)
    report = dict(gui=gui_fields(tmp, ident), cutMerge=cut(tmp, ident, False),
                  cutConflict=cut(tmp, ident, True), races=slow(tmp, ident), guiAction=gui_action(tmp, ident),
                  cutDuringAction=cut_during_action(tmp, ident))
    for name in ("fixed", "cover", "stock", "cut_merge", "cut_conflict", "inspect", "narrow", "adopt", "during"):
        shutil.copyfile(tmp / f"{name}.png", PROOF / f"{name}.png")
    (PROOF / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    print("GUI / CUT / MCP 复验完成", PROOF)


if __name__ == "__main__":
    with TemporaryDirectory(dir=SCRATCH) as path:
        main(Path(path))
