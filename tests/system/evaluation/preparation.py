"""Exercise runtime.prepare through the public SDK and two independent MCP connections."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import zipfile

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tests/system"))
from frontends.runtime import Peer
from sdk_fixture import copy_sdk

NAME = "test.preparation"
FORMAT = "test.result"
SCHEMA = dict(type="object", fields=dict(offset=dict(type="integer", default=5)))
REQUEST = dict(type="object", fields=dict(step=dict(type="integer", default=1)))
MANIFEST = dict(abi=49, name=NAME, title="无时间轴的准备测试", projection=FORMAT, schema=SCHEMA,
                player={"for": FORMAT, "as": "value"},
                actions=dict(copy=dict(title="复制当前值", background=True, args=dict(type="object", fields={}))),
                formats={FORMAT: dict(present="value", request=REQUEST)})
SOURCE = r"""
const ct = @import("cutrans");
const Factor = struct {
    scale: f64,
    pub fn init(_: *ct.Memory, _: void) !Factor {
        return .{ .scale = 3 };
    }
    pub fn deinit(_: *Factor, _: *ct.Memory) void {}
};

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const step = c.number(c.request(), "step");
    const offset = c.number(values, "offset");
    if (step == 100) {
        // Hold the speculative lane until the last subscriber leaves.
        // An uncancellable implementation times out in the test.
        for (0..200_000_000) |_| if (c.cancelled()) return null;
    }
    const h = ct.Pool(Factor, void).borrow(c, .{
        .kind = "test.factor/1", .key = "", .mode = .exclusive,
    }, {}) orelse return c.fail("no factor");
    defer h.release();
    const out = c.object() orelse return null;
    if (!c.putNumber(out, "n", h.item.scale * step + offset)) return null;
    return out;
}

export fn ct_play(raw: *ct.CT, projection: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const out = c.object() orelse return null;
    if (!c.putNumber(out, "n", -c.number(projection, "n"))) return null;
    return out;
}

export fn ct_action(raw: *ct.CT, _: ct.String, values: ct.Value, _: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    return c.clone(values);
}
"""


def build(sdk, work, services):
    plugin = work / NAME
    plugin.mkdir()
    (plugin / "plugin.json").write_text(json.dumps(MANIFEST))
    (plugin / "plugin.zig").write_text(SOURCE)
    for src in (plugin, ROOT / "plugins/src/ct.mcp"):
        if src != plugin and services:
            yield services.resolve() / "ct.mcp.cti"
            continue
        path = work / (src.name + ".cti")
        subprocess.run([sys.executable, "-B", sdk / "pack.py", src, path], cwd=work,
                       timeout=120, check=True, stdout=subprocess.DEVNULL)
        yield path


def exercise(a, b, ToolError):
    assert "runtime.prepare" in {tool["name"] for tool in a.tools()}
    space = a.call("blank")["space"]
    assert not a.call("job.list", space=space)["jobs"]
    assert not a.call("runtime.resources")["creates"]
    target = dict(space=space, id=a.call("create", space=space, plugin=NAME)["id"])
    key = dict(space=space, observer="one", viewId="desk")
    a.call("view.create", **key)
    before = a.call("view.list", space=space)

    def submit(peer=a, **options):
        record = peer.call("runtime.prepare", **target, **options)
        assert record["phase"] == ("sample" if "request" in options else "code")
        assert record["kind"] == "prepare" and "observation" not in record
        return record

    def command(op, job, peer=a):
        return peer.call("job." + op, space=space, job=job["job"])

    def wait(job, expected="prepared"):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            item = command("status", job)
            if item["status"] == expected:
                return item
            assert item["status"] in ("running", "queued"), item
            time.sleep(.002)
        raise TimeoutError(item)

    def observe(step, expected, **options):
        result = b.call("observe", **target, request=dict(step=step), **options)
        assert result["value"]["n"] == expected, result

    def busy():
        first = wait(submit(request=dict(step=100)), "running")
        second = submit(b, request=dict(step=100))
        assert second["merged"] and first["job"] != second["job"], (first, second)
        command("discard", first)
        assert command("status", second)["status"] == "running"
        return second

    initial = wait(submit(player=NAME))
    assert initial["codeNs"] > 0 and initial["sampleNs"] == a.call("runtime.resources")["creates"] == 0
    sample = wait(submit(request={}))
    assert sample["sampleNs"] > 0 and a.call("runtime.resources")["creates"] == 1
    observe(2, 11, stats=True)
    resources = a.call("runtime.resources")
    assert resources["hits"] == 1 and resources["leases"] == 0
    assert a.call("view.list", space=space) == before
    assert a.call("state", space=space)["revision"] == 1
    for op in ("commit", "observe"):
        try:
            command(op, sample)
        except ToolError as e:
            assert e.payload["err"] == "JobNotReady", e.payload
        else:
            raise AssertionError(op)

    held = busy()
    queued = submit(request={"step": 4})
    joined = submit(b, request={"step": 4})
    assert queued["status"] == "queued" and joined["merged"]
    command("cancel", queued)
    player = submit(request={"step": 4}, player=NAME)
    assert not player["merged"]
    # The prediction lane cannot block a real action for the same composition.
    action = b.call("job.start", **target, name="copy", args={})
    wait(action, "ready")
    command("discard", action)
    start = time.perf_counter_ns()
    observe(6, 23)
    a.call("patch", **target, revision=1, patches=[dict(op="replace", path="/offset", value=8)])
    now = submit(request={"step": 4})
    assert not now["merged"] and now["baseRevision"] == 2
    assert command("status", held)["status"] == "running"
    foreground_ms = (time.perf_counter_ns() - start) / 1e6
    start = time.perf_counter_ns()
    assert command("cancel", held, b)["status"] == "cancelled"
    shared = wait(joined)
    assert shared["baseRevision"] == 1 and shared["revision"] == 2
    assert command("status", queued)["status"] == "cancelled"
    wait(player)
    current = wait(now)
    drain_ms = (time.perf_counter_ns() - start) / 1e6
    observe(4, -20, player=NAME)
    observe(4, 20)
    rejected = wait(submit(request={"t": 1}), "failed")
    assert "UnknownRequestField" in rejected["error"], rejected
    bad_player = wait(submit(player="missing.player"), "failed")
    assert "MissingPackage" in bad_player["error"], bad_player

    # Removing all subscribers, including the first running one, releases the lane.
    for i in range(12):
        blocker = busy()
        command("discard", blocker)
        wait(submit(request={"step": 10 + i}))
    held = busy()
    paused = submit(request={"step": 3})
    a.call("runtime.trim", level="warning")
    assert submit(request={})["status"] == "cancelled"
    command("discard", held)
    assert wait(paused, "cancelled")["message"]
    observe(5, 23)
    for item in a.call("job.list", space=space)["jobs"]:
        command("discard", item)
    assert not a.call("job.list", space=space)["jobs"]
    assert a.call("state", space=space)["revision"] == 2
    a.call("close", space=space)
    return dict(code=initial, sample=sample, joined=shared, latest=current,
                foregroundWhileBlockedMs=foreground_ms, cancelThroughQueueMs=drain_ms,
                instanceHits=resources["hits"], invalidRequest=rejected["error"],
                concurrentAction=True, pressureCancelled=True, independentCancel=True, discardedPairs=12)


def desktop(host, services, package, env, work):
    from client import Client, install_services
    profile = work / "desktop"
    env = dict(env, CUTRANS_HOME=str(profile))
    install_services(host, profile, services, env=env)

    def connect(mode):
        client = Client(host, mode=mode)
        client.env = env
        return client

    with connect("isolated") as setup:
        setup.call("install", path=str(package))
        setup.call("env.create", environment="预热")
        space = setup.call("open", environment="预热")["space"]
        item = setup.call("create", space=space, plugin=NAME)["id"]
        setup.call("env.flush", space=space)
        setup.call("close", space=space)

    ready = work / "ready.json"
    targets = work / "tasks.json"
    shot = Path(os.environ["CUTRANS_PROOF_DIR"]) / "preparation.png"
    script = f"resize:920x650;id:tab/tasks;targets:{ready};live:2.5;targets:{targets};live:0.4"
    command = [host.with_name("cutrans"), "--studio", "--silent", "--environment", "预热",
               "--nanoui-dark", f"--nanoui-snapshot={shot}", f"--nanoui-script={script}"]
    with subprocess.Popen(command, env=env, cwd=work, text=True, stdout=subprocess.PIPE) as app:
        try:
            until = time.monotonic() + 15
            while not ready.is_file():
                assert app.poll() is None and time.monotonic() < until
                time.sleep(.01)
            with connect("attach") as client:
                current, = client.call("env.list")["spaces"]
                key = dict(space=current["space"], id=item)
                receipts = {}

                def job(op, record):
                    return client.call("job." + op, space=key["space"], job=record["job"])

                def wait(record, status):
                    while True:
                        result = job("status", record)
                        if result["status"] == status:
                            return result
                        assert result["status"] in ("queued", "running") and time.monotonic() < until, result
                        time.sleep(.005)

                # A real pending action must stay above more recent preparation.
                client.call("patch", **key, revision=1, patches=[dict(op="replace", path="/offset", value=8)])
                action = wait(client.call("job.start", **key, name="copy", args={}), "ready")
                barrier = wait(client.call("runtime.prepare", **key, request=dict(step=100)), "running")
                params = dict(**key, revision=1, request=dict(step=11), player=NAME)
                original = client.call("runtime.prepare", **params)
                shared = client.call("runtime.prepare", **params)
                assert shared["merged"]
                job("discard", original)
                job("discard", barrier)
                receipts[shared["job"]] = wait(shared, "prepared")
                code = client.call("runtime.prepare", **key)
                receipts[code["job"]] = wait(code, "prepared")
                assert client.call("state", space=key["space"])["revision"] == 2
                records = client.call("job.list", space=key["space"])["jobs"]
                assert [row["job"] for row in records] == [action["job"], shared["job"], code["job"]]
            output, _ = app.communicate(timeout=15)
        finally:
            if app.poll() is None:
                app.terminate()
                app.wait(timeout=8)
    state = json.loads(output)
    assert app.returncode == 0 and state["route"] == "tasks" and state["revision"] == 2
    assert shot.stat().st_size > 1000
    seen = {entry["id"]: entry for entry in json.loads(targets.read_text())}
    summaries = {}
    commit = seen["job/" + action["job"] + "/commit"]
    assert commit["available"] and seen["job/" + action["job"] + "/preview"]["available"]
    for token, receipt in receipts.items():
        row = seen["prepare/" + token]
        assert row["action"] == "prepared" and row["role"] == "static_text", row
        assert row["visiblePixels"]["h"] > 0 and not row["occludedPixels"], row
        assert row["visiblePixels"]["y"] > commit["visiblePixels"]["y"]
        assert f'基于修订 {receipt["baseRevision"]}' in row["label"], row
        if receipt["merged"]:
            assert "共用计算" in row["label"] and "当前修订 2" in row["label"], row
        else:
            assert receipt["baseRevision"] == 2 and "当前修订" not in row["label"], row
        assert seen["job/" + token + "/discard"]["available"]
        assert "job/" + token + "/commit" not in seen and "job/" + token + "/preview" not in seen
        timings = [float(v) for v in re.findall(r"([0-9.]+) ms", row["label"])]
        expected = ["codeNs", "sampleNs"] if receipt["phase"] == "sample" else ["codeNs"]
        assert len(timings) == len(expected), (row, expected)
        for value, field in zip(timings, expected):
            assert abs(value - receipt[field] / 1e6) <= .005001, (receipt, row)
        summaries[receipt["phase"]] = dict(label=row["label"], timing=receipt)
    return summaries


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--release", type=Path)
    parser.add_argument("--host", type=Path)
    parser.add_argument("--runtime", type=Path)
    parser.add_argument("--gui", action="store_true")
    parser.add_argument("--services", type=Path)
    args = parser.parse_args()
    services = args.services or (args.release / "Plugins" if args.release else None)
    if args.gui and services is None:
        parser.error("--gui requires --release or --services")
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        work = Path(tmp)
        if args.release:
            with zipfile.ZipFile(next(args.release.glob("Cutrans-SDK-*.zip"))) as archive:
                archive.extractall(work)
            sdk = work / "SDK"
            host = next(args.release.glob("Cutrans *.app/Contents/MacOS/cutrans-headless")).resolve()
            runtime = host.parents[1] / "Resources/Runtime/libcutrans-llvm.dylib"
        else:
            sdk = copy_sdk(ROOT / "sdk", work / "SDK")
            host, runtime = args.host.resolve(), args.runtime.resolve()
        sys.path.insert(0, str(sdk))
        from client import Client, ToolError
        packages = list(build(sdk, work, services))
        env = dict(os.environ, HOME=str(work), CUTRANS_HOME=str(work / "profile"),
                   CUTRANS_RUNTIME=str(runtime), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/")
        settings = dict(env=env, cwd=work)
        with Peer(dict(exe=host, settings=settings), "serve") as owner:
            for path in packages:
                owner.call("install", path=str(path))
            a, b = (Client(host, mode="attach") for _ in range(2))
            a.env = b.env = env
            with a, b:
                report = exercise(a, b, ToolError)
        report["host"] = sha256(host.read_bytes()).hexdigest()
        if args.gui:
            report["desktop"] = desktop(host, services.resolve(), packages[0], env, work)
    output = Path(os.environ["CUTRANS_PROOF_DIR"]) / "preparation.json"
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(output)


if __name__ == "__main__":
    main()
