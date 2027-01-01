"""Run from a managed task, passing the frozen release directory."""
from collections import Counter
from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


AUTHOR = Path(__file__).resolve().parent
RELEASE = Path(sys.argv[1]).resolve()
SDK = RELEASE / "SDK"
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])
SCRATCH = Path(os.environ["CUTRANS_SCRATCH_DIR"])
sys.path.insert(0, str(SDK))
from automation import Pause
from client import Client, ToolError, install_services

POOL, LIGHT, BALANCE = "lab.sampling", "lab.brightness", "lab.balance"
APPS = (LIGHT, BALANCE)
ENDPOINT = RELEASE / "Cutrans 0.49.app/Contents/MacOS"
HOST = ENDPOINT / "cutrans-headless"
GUI = ENDPOINT / "cutrans"
PROJECT = "亮度统计"


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def freeze():
    paths = [*AUTHOR.glob("*.zig"), *AUTHOR.glob("lab.*/*.json"), *AUTHOR.glob("lab.*/*.zig")]
    manifest = {str(p.relative_to(AUTHOR)): digest(p) for p in sorted(paths)}
    record = json.dumps(manifest, sort_keys=True, indent=2) + "\n"
    print("作者源码 SHA-256", sha256(record.encode()).hexdigest(), flush=True)
    (PROOF / "sources.json").write_text(record)
    return sha256(record.encode()).hexdigest()


@lru_cache(None)
def expected(consumer):
    first = 0 if consumer == LIGHT else 128
    totals = [sum(1 + ((x + 9) * (y + 17)) % 251 for x in range(1024))
              for y in range(first, first + 257)]
    if consumer == LIGHT:
        return {"energy": sum(totals)}
    return {"moment": sum(i * v for i, v in enumerate(totals, 1))}


def sdk_script(script, *args):
    return subprocess.check_output([sys.executable, "-B", SDK / script, *args],
                                   cwd=os.environ["TMPDIR"], timeout=240)


def pack(tmp):
    packages = {}
    for name in (POOL, *APPS):
        file = tmp / (name + ".cti")
        libs = [] if name == POOL else ["--lib", packages[POOL]]
        sdk_script("pack.py", AUTHOR / name, file, *libs)
        packages[name] = file
    return packages


def simulate():
    results = {}
    for app in APPS:
        args = [AUTHOR / app, "--lib", AUTHOR / POOL, "--warmup", "{}", "--shrink"]
        trial = json.loads(sdk_script("mock.py", *args))
        assert trial["result"] == expected(app), trial["result"]
        assert trial["instances"] == dict(creates=258, hits=258, destroys=258)
        assert trial["shrunk"] == 257 and trial["shrunkBytes"] == 257 * 4096
        assert not any(trial["memory"]["current"].values())
        assert trial["memory"]["peak"]["retainedBytes"] == 257 * (4096 + 16) + 1028
        disabled = json.loads(sdk_script("mock.py", *args, "--memory-budget", "0"))
        assert disabled["result"] == expected(app) and not any(disabled["instances"].values())
        results[app] = {k: trial[k] for k in ("result", "instances", "shrunk", "shrunkBytes")}
        results[app]["withoutPool"] = disabled["result"]
        print("模拟", app, results[app], flush=True)
    return results


def observe(c, space, ids, name):
    result = c.call("observe", space=space, id=ids[name], request={}, stats=True)
    assert result["value"] == expected(name), result
    sample, = result["stats"]["samples"]
    assert sample["id"] == ids[name] and not sample["memoHit"]
    return result["value"]


def totals(report):
    fields = ("requests", "creates", "hits", "destroys", "leases", "idle", "bytes",
              "managedBytes", "knownBytes", "estimatedBytes", "unknownCount",
              "idleBytes", "shrinks", "shrinkBytes", "failures", "rejected", "allocationDenied")
    return {key: report[key] for key in fields}


def validate_full(report, shrunk=False):
    rows = report["entries"]
    numbers = [r["instance"] for r in rows]
    assert numbers == sorted(set(numbers)) and min(numbers) > 0
    assert report["entryPage"] == dict(total=387, offset=0, nextAfter=None)
    assert Counter(r["provider"] for r in rows) == {POOL: 385, LIGHT: 1, BALANCE: 1}
    assert report["idle"] == len(rows) and report["leases"] == 0
    assert report["bytes"] == report["idleBytes"] == 385 * (16 if shrunk else 4112) + 2 * 1028
    for key in ("bytes", "managedBytes", "knownBytes", "estimatedBytes", "unknownCount", "leases"):
        assert report[key] == sum(row[key] for row in rows)
    for row in rows:
        assert row["status"] == "idle" and "key" not in row
        assert row["managedBytes"] == row["bytes"] and row["unknownCount"] == 0
        assert not row["estimatedBytes"] and not row["knownBytes"]
        if row["provider"] == POOL:
            assert (row["kind"], row["mode"]) == ("luma/1", "shared")
            spare = 0 if shrunk else 4096
            assert row["bytes"] == 16 + spare
            assert row["pool"] == dict(activeBytes=16, idleBytes=spare, reclaimableBytes=spare,
                                       idleDelayMs=0, reports=2 if shrunk else 1)
            assert row["shrinkBytes"] == 4096 - spare
        else:
            assert (row["kind"], row["mode"]) == ("profile/1", "exclusive")
            assert row["bytes"] == 1028 and row["pool"] is None
    assert len({r["digest"] for r in rows if r["provider"] == POOL}) == 1
    return numbers


def check_pages(c, full):
    summary = c.call("runtime.resources")
    assert "entries" not in summary and "entryPage" not in summary
    assert totals(summary) == totals(full)
    rows = full["entries"]
    pool = [r for r in rows if r["provider"] == POOL]
    cases = {}

    def page(query, matching):
        if query.get("after", 0):
            offset = sum(r["instance"] <= query["after"] for r in matching)
        else:
            offset = 0
        expected_rows = matching[offset:offset + query.get("limit", 64)]
        end = offset + len(expected_rows)
        cursor = expected_rows[-1]["instance"] if end < len(matching) else None
        data = c.call("runtime.resources", instances=query)
        assert totals(data) == totals(full)
        assert data["entries"] == expected_rows, (query, len(expected_rows))
        assert data["entryPage"] == dict(total=len(matching), offset=offset, nextAfter=cursor)
        return data

    for desc, spec, matching in (("default", {}, rows), ("largest", {"limit": 256}, rows),
                                 ("pool", {"provider": POOL, "limit": 13}, pool)):
        merged, sizes = [], []
        while True:
            data = page(spec, matching)
            merged.extend(data["entries"])
            sizes.append(len(data["entries"]))
            cursor = data["entryPage"]["nextAfter"]
            if cursor is None:
                break
            spec["after"] = cursor
        assert merged == matching
        cases[desc] = sizes
    pivot = pool[190]
    num = pivot["instance"]
    page({"instance": num}, [pivot])
    page({"instance": num, "provider": LIGHT}, [])
    page({"instance": num, "provider": POOL, "limit": 1}, [pivot])
    page({"instance": num, "after": num}, [pivot])
    page({"after": num - 1, "limit": 1}, rows)
    page({"after": 2**53 - 1}, rows)
    page({"provider": POOL[:-1]}, [])
    rejected = []
    for op, query in (("runtime.resources", {"limit": 257}), ("runtime.resources", {"limit": 0}),
                      ("runtime.resources", {"after": -1}), ("runtime.resources", {"instance": 0}),
                      ("runtime.trim", {"provider": POOL})):
        try:
            c.call(op, instances=query)
        except ToolError as error:
            rejected.append(error.payload["err"])
        else:
            raise AssertionError((op, query))
    assert c.call("runtime.resources", instances="all")["entries"] == rows
    return dict(pages=cases, exactNumber=num, rejected=rejected)


def assert_empty(report, *, detailed):
    assert report["idle"] == report["bytes"] == report["leases"] == 0
    if detailed:
        assert report["entries"] == [] and report["entryPage"] == dict(total=0, offset=0, nextAfter=None)
    else:
        assert "entries" not in report and "entryPage" not in report


def desktop(tmp, home, dark):
    theme = "dark" if dark else "light"
    width = "924x680" if dark else "1280x800"
    stage = tmp / theme
    stage.mkdir()
    start, warning, cleared = [Pause(stage, timeout=90) for _ in range(3)]

    def capture(name):
        path = stage / (name + ".json")
        return "targets:" + str(path)

    def screenshot(name):
        return "snap:" + str(PROOF / f"{theme}-{name}.png")

    # 脚本必须在启动时完整传入，所以恢复桌面前先用 MCP 检查本次进程的两个控件号。
    steps = [
        "resize:" + width, "id:tab/tasks", start.step, "id:runtime/resources",
        capture("overview"), screenshot("overview"), "id:runtime/instances", capture("all"),
        "id:runtime/provider/2", capture("pool"), "id:runtime/next", capture("second"),
        screenshot("second"), "id:runtime/previous", capture("previous"), "id:runtime/next",
        "id:runtime/only/18", capture("single"), "id:runtime/reset", "id:runtime/shrink",
        capture("shrunk"), screenshot("shrunk"), warning.step,
        "id:runtime/overview", "id:runtime/trim", capture("cleared"), cleared.step,
    ]
    args = [GUI, "--studio", "--silent", "--environment", PROJECT,
            "--nanoui-snapshot=" + str(stage / "end.png"), "--nanoui-script=" + ";".join(steps)]
    if dark:
        args.append("--nanoui-dark")
    proc = subprocess.Popen(args, stdout=subprocess.PIPE, text=True)
    try:
        start.wait(proc)
        with Client(HOST, home=home, mode="attach") as c:
            current, = c.call("env.list")["spaces"]
            assert current["environment"] == PROJECT
            space = current["space"]
            assert_empty(c.call("runtime.resources"), detailed=False)
            ids = {app: c.call("create", space=space, plugin=app)["id"] for app in APPS}
            values = {LIGHT: observe(c, space, ids, LIGHT)}
            first = c.call("runtime.resources", instances="all")
            assert first["creates"] == first["idle"] == 258 and first["hits"] == 0
            assert first["bytes"] == 257 * 4112 + 1028
            values[BALANCE] = observe(c, space, ids, BALANCE)
            full = c.call("runtime.resources", instances="all")
            original = validate_full(full)
            assert (full["requests"], full["creates"], full["hits"]) == (516, 387, 129)
            rows = full["entries"]
            pool = [row for row in rows if row["provider"] == POOL]
            assert all(row["instance"] == old["instance"] for row, old in zip(rows, first["entries"]))
            assert [r["hits"] for r in pool] == [0] * 128 + [1] * 129 + [0] * 128
            assert [pool[0]["instance"], pool[16]["instance"]] == [2, 18]
            pages = check_pages(c, full)
            start.resume()
            warning.wait(proc)
            reduced = c.call("runtime.resources", instances="all")
            assert validate_full(reduced, shrunk=True) == original
            assert reduced["shrinkBytes"] == 385 * 4096
            assert reduced["shrinks"] == 385
            for app in APPS:
                observe(c, space, ids, app)
            again = c.call("runtime.resources")
            assert again["creates"] == 387 and again["hits"] == 129 + 516
            warning.resume()
            cleared.wait(proc)
            gone = c.call("runtime.resources", instances="all")
            assert_empty(gone, detailed=True)
            assert gone["destroys"] == 387
            record = c.call("env.flush", space=space)
            assert record["revision"] == record["savedRevision"] == 2
            cleared.resume()
        out, _ = proc.communicate(timeout=45)
        assert proc.returncode == 0 and json.loads(out)["revision"] == 2
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate()

    def targets(name):
        return {row["id"]: row for row in json.loads((stage / (name + ".json")).read_bytes())}

    overview = targets("overview")
    stats = overview["runtime/counters"]["value"]
    for term in ("申请 516", "创建 387", "复用 129", "释放 0"):
        assert term in stats
    assert "闲置 387" in overview["runtime/summary"]["value"]
    ranges = {}
    for label, text, expected_row in [
        ("all", "1–16 / 387", rows[0]), ("pool", POOL + " 1–16 / 385", pool[0]),
        ("second", POOL + " 17–32 / 385", pool[16]), ("previous", POOL + " 1–16 / 385", pool[0]),
        ("single", "#18 1–1 / 1", pool[16]),
    ]:
        controls = targets(label)
        ranges[label] = controls["runtime/range"]["value"].strip()
        assert ranges[label] == text
        heading = controls["runtime/instance/0"]["label"]
        assert heading.startswith("#" + str(expected_row["instance"]) + " ")
        for field in ("kind", "digest", "provider"):
            assert expected_row[field] in heading
    assert "可收缩 0B" in targets("shrunk")["runtime/instance/1"]["value"]
    after = targets("cleared")
    assert "释放 387" in after["runtime/counters"]["value"]
    assert "闲置 0 0B" in after["runtime/summary"]["value"]
    return dict(dimensions=width, values=values, revision=record["savedRevision"], ranges=ranges,
                first=totals(first), combined=totals(full), pages=pages, reduced=totals(reduced),
                reused=totals(again), cleared=totals(gone)), ids


def reopen(home, ids, disabled=False):
    with Client(HOST, home=home, mode="isolated") as c:
        space = c.call("open", environment=PROJECT)["space"]
        assert c.call("env.status", space=space)["revision"] == 2
        assert_empty(c.call("runtime.resources"), detailed=False)
        for app in reversed(APPS):
            observe(c, space, ids, app)
        full = c.call("runtime.resources", instances="all")
        if disabled:
            assert_empty(full, detailed=True)
            assert full["rejected"] == 516 and full["creates"] == full["hits"] == 0
            return totals(full)
        numbers = validate_full(full)
        assert full["creates"] == 387 and full["hits"] == 129
        warning = c.call("runtime.trim", level="warning", instances="all")
        assert validate_full(warning, shrunk=True) == numbers
        assert warning["shrunk"] == 385 and warning["shrunkBytes"] == 385 * 4096
        cursor = c.call("runtime.resources", instances={"limit": 64})["entryPage"]["nextAfter"]
        gone = c.call("runtime.trim", level="critical", instances="all")
        assert_empty(gone, detailed=True)
        assert gone["trimmed"] == 387
        for app in APPS:
            observe(c, space, ids, app)
        rebuilt = c.call("runtime.resources", instances="all")
        fresh = validate_full(rebuilt)
        assert min(fresh) > max(numbers) and rebuilt["creates"] == 774
        assert c.call("runtime.resources", instances={"instance": cursor})["entries"] == []
        continued = c.call("runtime.resources", instances={"after": cursor})
        assert continued["entryPage"]["offset"] == 0 and continued["entries"] == rebuilt["entries"][:64]
        cleared = c.call("runtime.trim")
        assert_empty(cleared, detailed=False)
        assert cleared["trimmed"] == 387 and cleared["destroys"] == 774
        assert c.call("env.status", space=space)["revision"] == 2
        return dict(warning=totals(warning), critical=totals(gone), rebuilt=totals(rebuilt),
                    cursor=cursor, nextNumber=fresh[0], cleared=totals(cleared))


def remove_reader(home, packages):
    # 空白空间没有磁盘作品。关闭它以后，只卸下第一个读者，再看另一位的工作区。
    install_services(HOST, home, RELEASE / "Plugins", services="mcp")
    with Client(HOST, home=home, mode="isolated") as c:
        for path in packages.values():
            c.call("install", path=str(path))
        space = c.call("blank")["space"]
        ids = {app: c.call("create", space=space, plugin=app)["id"] for app in APPS}
        for app in APPS:
            observe(c, space, ids, app)
        full = c.call("runtime.resources", instances="all")
        validate_full(full)
        head = c.call("runtime.resources", instances={"limit": 64})
        assert head["entries"] == full["entries"][:64]
        cursor = head["entryPage"]["nextAfter"]
        c.call("close", space=space)
        c.call("uninstall", plugin=LIGHT)
        rest = c.call("runtime.resources", instances="all")
        assert rest["entries"] == full["entries"][1:] and rest["bytes"] == full["bytes"] - 1028
        assert rest["destroys"] == 1
        page = c.call("runtime.resources", instances={"after": cursor, "limit": 64})
        assert page["entries"] == full["entries"][64:128]
        assert page["entryPage"] == dict(total=386, offset=63, nextAfter=page["entries"][-1]["instance"])
        space = c.call("blank")["space"]
        ids = {BALANCE: c.call("create", space=space, plugin=BALANCE)["id"]}
        observe(c, space, ids, BALANCE)
        kept = c.call("runtime.resources")
        assert kept["creates"] == 387 and kept["hits"] == 129 + 258
        c.call("close", space=space)
        for name in (BALANCE, POOL):
            c.call("uninstall", plugin=name)
        gone = c.call("runtime.resources", instances="all")
        assert_empty(gone, detailed=True)
        assert gone["destroys"] == 387
        return dict(after=cursor, nextNumber=page["entries"][0]["instance"], page=page["entryPage"],
                    uninstalled=totals(rest), otherReader=totals(kept), cleared=totals(gone))


def main():
    result = dict(sourceSHA256=freeze())
    with TemporaryDirectory(dir=SCRATCH) as directory:
        tmp = Path(directory)
        os.environ["TMPDIR"] = directory
        os.environ.pop("CUTRANS_PROVIDERS", None)
        packages = pack(tmp)
        result["ctiSHA256"] = {name: digest(path) for name, path in packages.items()}
        result["mock"] = simulate()
        for dark in (False, True):
            theme = "dark" if dark else "light"
            home = tmp / ("profile-" + theme)
            os.environ["CUTRANS_INSTANCE_BYTES"] = str(64 * 1024 * 1024)
            os.environ["CUTRANS_HOME"] = str(home)
            result["services"] = install_services(HOST, home, RELEASE / "Plugins",
                                                   services=["mcp", "gui", "encode.png"])
            with Client(HOST, home=home, mode="isolated") as c:
                for name, file in packages.items():
                    assert c.call("install", path=str(file))["name"] == name
                c.call("env.create", environment=PROJECT)
            result[theme], ids = desktop(tmp, home, dark)
            print(theme, result[theme]["ranges"], flush=True)
            if not dark:
                result["reopen"] = reopen(home, ids)
                os.environ["CUTRANS_INSTANCE_BYTES"] = "0"
                result["disabled"] = reopen(home, ids, disabled=True)
        result["removeReader"] = remove_reader(tmp / "single-reader", packages)
    (PROOF / "result.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
    print(PROOF / "result.json")


if __name__ == "__main__":
    main()
