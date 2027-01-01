"""Isolated MCP regression for background actions and read dependencies."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services
import disk

ROOT = Path(__file__).resolve().parents[3]
FIXTURES = ROOT / "tests/system/fixtures"


def check(host, runtime, root):
    sdk = shutil.copytree(ROOT / "sdk", root / "SDK")
    sys.path.insert(0, str(sdk))
    from client import Client, ToolError

    # Build only public SDK sources. Compile the exact code shown to authors.
    example = root / "sum"
    example.mkdir()
    doc = (sdk / "docs/Jobs.md").read_text()
    for kind, suffix in (("json", "json"), ("c", "c")):
        code = re.search(chr(96) * 3 + kind + r"\n(.*?)" + chr(96) * 3, doc, re.S)[1]
        (example / ("plugin." + suffix)).write_text(code)
    packages = [example]
    for src in (FIXTURES / "jobs.demo", FIXTURES / "demo.rows",
                *(FIXTURES / "probe" / n for n in ("stations", "meter", "record")),
                *(FIXTURES / "contract" / n for n in ("stations", "gauge"))):
        pkg = shutil.copytree(src, root / (src.parent.name + "." + src.name))
        if src.parent.name == "contract":
            shutil.copyfile(src.parent / "query.h", pkg / "query.h")
        manifest = pkg / "plugin.json"
        spec = json.loads(manifest.read_bytes())
        if src.name == "demo.rows":
            spec["actions"]["copy"]["background"] = True
        if src.name == "jobs.demo":
            bake = spec["actions"]["bake"]
            bake["output"] = True
            bake["args"]["fields"]["mode"]["enum"].extend(["name", "offset", "store", "logic", "empty"])
        manifest.write_text(json.dumps(spec, ensure_ascii=False))
        packages.append(pkg)
    archives = []
    for src in packages:
        out = root / (src.name + ".cti")
        subprocess.run([sys.executable, "-B", sdk / "pack.py", src, out],
                       cwd=root, check=True, stdout=subprocess.DEVNULL)
        archives.append(out)

    report = {"host": hashlib.sha256(host.read_bytes()).hexdigest(), "rejected": [], "stale": []}
    home = root / "home"
    prepare_services(host, home, runtime=runtime)
    c = Client(host, home=home, mode="isolated")
    c.env.update(CUTRANS_RUNTIME=str(runtime), HOME=str(root), TMPDIR=str(root) + "/")
    with c:
        tools = {tool["name"] for tool in c.tools()}
        assert {"job." + name for name in "start list status observe cancel discard commit".split()} <= tools
        for path in archives:
            c.call("install", path=str(path))
        c.call("env.create", environment="jobs")
        space = c.call("open", environment="jobs")["space"]
        other = c.call("blank")["space"]
        file = home / "Environments/jobs"

        def call(operation, **args):
            return c.call(operation, space=space, **args)

        def fail(operation, error=None, **args):
            call("env.flush")
            before = call("state"), disk.files(file)
            try:
                c.call(operation, **{"space": space, **args})
            except ToolError as exc:
                if error:
                    assert error in str(exc), exc
                report["rejected"].append(exc.payload["err"])
            else:
                raise AssertionError((operation, args))
            assert before == (call("state"), disk.files(file))

        def start(target, name, args, **kwargs):
            job = call("job.start", id=target, name=name, args=args, **kwargs)
            assert job["status"] == "queued"
            return job["job"]

        def wait(key, status="ready"):
            until = time.monotonic() + 20
            while time.monotonic() < until:
                response = call("job.status", job=key)
                assert 0 <= response["progress"] <= 1
                if response["status"] == status and (status != "running" or response["progress"] > 0):
                    return response
                assert response["status"] in ("queued", "running"), response
                time.sleep(.01)
            raise AssertionError(response)

        def create(plugin, **values):
            return call("create", plugin=plugin, values=values)["id"]

        def patch(target, path, value):
            return call("patch", id=target, patches=[dict(op="replace", path=path, value=value)])["revision"]

        def stale(key, expected):
            status = call("job.status", job=key)
            assert status["stale"] is bool(expected), status
            if expected:
                assert expected in status["staleReason"], status
                report["stale"].append(status["staleReason"])
                fail("job.observe", "StaleJob", job=key)
                fail("job.commit", "StaleJob", job=key)

        total = create("example.sum")
        started = start(total, "calculate", {"steps": 100})
        assert not wait(started)["stale"]
        assert call("job.observe", job=started)["value"]["total"] == 5050
        assert call("observe", id=total)["value"]["total"] == 0
        assert call("job.commit", job=started)["status"] == "committed"
        assert call("job.cancel", job=started)["status"] == "committed"
        fail("job.commit", "JobNotReady", job=started)

        source = create("demo.jobs")
        target = create("demo.jobs", source=source)
        base = call("state")["revision"]
        bake = dict(id=target, name="bake", args={"steps": 5})
        # A file job can sample a historical snapshot, including repeated
        # reads after chunk resets, without submitting any edit.
        output = root / "delivery"
        output.mkdir()
        dest = output / "proof"
        fail("job.start", "ExpectedAbsolutePath", **bake, output="relative")
        fail("job.start", "PathAlreadyExists", **bake, output=str(output))
        fail("job.start", "OutputNotSupported", id=target, name="append", args={}, output=str(dest))
        call("env.flush")
        untouched = call("state"), disk.files(file)
        export = start(target, "bake", {"steps": 5}, output=str(dest), request={"t": 42})
        done = wait(export, "exported")
        usage = c.call("runtime.resources")
        assert not usage["scratch"]["leaks"] and not usage["scratch"]["bytes"], usage["scratch"]
        assert not usage["cache"]["outputBytes"] and usage["cache"]["outputPeakBytes"] == 2 << 20, usage["cache"]
        assert done["files"] == [dict(name="校样.bin", bytes=6), dict(name="steps.bin", bytes=5)]
        assert done == call("job.list")["jobs"][-1] and not done["stale"] and not done["stagedCount"]
        assert done["output"] == str(dest) and done["baseRevision"] == done["revision"] == base
        assert (dest / "校样.bin").read_bytes() == b"\x05" * 6
        assert (dest / "steps.bin").read_bytes() == b"\x05" * 5
        fail("job.commit", "JobNotReady", job=export)
        fail("job.observe", "JobNotReady", job=export)
        assert call("job.cancel", job=export)["status"] == "exported"
        call("job.discard", job=export)
        fail("job.start", "PathAlreadyExists", **bake, output=str(dest))
        failures = {}
        for mode, expected in (("name", "InvalidOutputName"), ("offset", "InvalidOutputOffset"),
                               ("empty", "MissingOutput"), ("logic", "InvalidOutputResult"),
                               ("store", "UnsupportedPluginCallback"), ("fail", "模拟导出失败")):
            ref = start(target, "bake", {"mode": mode}, output=str(output / mode))
            error = wait(ref, "failed")["error"]
            assert expected in error and list(output.iterdir()) == [dest], error
            failures[mode] = error
        race = output / "race"
        ref = start(target, "bake", {"steps": 8}, output=str(race))
        wait(ref, "running")
        assert not race.exists()
        race.mkdir()
        assert "PathAlreadyExists" in wait(ref, "failed")["error"]
        assert not list(race.iterdir())
        stopped = start(target, "bake", {"mode": "ignore", "steps": 6}, output=str(output / "stop"))
        wait(stopped, "running")
        assert call("job.cancel", job=stopped)["status"] == "cancelled"
        # A job on the same target cannot start until the cancelled worker
        # has actually unwound and cleared its hidden staging directory.
        wait(start(target, "bake", {"mode": "empty"}, output=str(output / "barrier")), "failed")
        assert set(output.iterdir()) == {dest, race} and (dest / "校样.bin").read_bytes() == b"\x05" * 6
        assert untouched == (call("state"), disk.files(file))
        report["fileExport"] = dict(files=done["files"], revision=base, failures=failures,
                                    raceRejected=True, cancelledAndClean=True,
                                    outputPeakBytes=usage["cache"]["outputPeakBytes"],
                                    outputBytes=usage["cache"]["outputBytes"])
        fail("action", "RequiresBackgroundJob", **bake)
        fail("job.start", "NotBackgroundAction", id=target, name="reset", args={})
        fail("job.start", "TargetMismatch", **bake, plugin="example.sum")
        fail("job.start", "MissingComposition", **bake, revision=base-1)
        fail("job.start", "StaleRevision", **bake, revision=base+1)
        fail("job.start", id=target, name="bake", args={"steps": 0})
        fail("job.start", "BelowMinimum", id=target, name="bake", args={}, request={"width": 0})
        running = start(target, "bake", {"steps": 25})
        assert wait(running, "running")["message"] == "正在排版"
        queued = start(target, "bake", {})
        assert call("job.status", job=queued)["status"] == "queued"
        assert call("job.cancel", job=queued)["status"] == "cancelled"
        fail("job.commit", "JobNotReady", job=running)
        fail("job.status", "MissingJob", job=running, space=other)
        # A busy space does not serialize another space's requests.
        peer = c.call("create", space=other, plugin="example.sum")["id"]
        command = c.call("job.start", space=other, id=peer, name="calculate", args={"steps": 10})
        deadline = time.monotonic() + 10
        while c.call("job.status", space=other, job=command["job"])["status"] != "ready":
            assert time.monotonic() < deadline
            time.sleep(.01)
        assert call("job.status", job=running)["status"] == "running"
        c.call("close", space=other)
        # The worker reads the upstream only after all sleep calls. It must see
        # the pinned value despite edits, undo history movement and a live render.
        patch(source, "/seed", 9)
        assert call("observe", id=source)["value"]["seed"] == 9
        done = wait(running)
        assert done["message"] == "原始刻度" and done["stagedCount"] == 2, done
        stale(running, f"#{source}")
        assert call("job.discard", job=running)["status"] == "discarded"
        past = start(target, "bake", {"steps": 3}, revision=base, output=str(output / "past"))
        assert wait(past, "exported")["baseRevision"] == base
        assert (output / "past/校样.bin").read_bytes() == bytes([3, 5, 5, 5])
        fail("job.status", "MissingJob", job=running)
        call("env.flush")
        before = call("state"), disk.files(file)
        for mode in ("ok", "ignore"):
            cancelled = start(target, "bake", {"steps": 6, "mode": mode})
            wait(cancelled, "running")
            assert call("job.cancel", job=cancelled)["status"] == "cancelled"
            barrier = start(target, "bake", {"steps": 1, "mode": "fail"})
            failed = wait(barrier, "failed")
            assert "模拟排版失败" in failed["error"] and failed["stagedCount"] == 0
            assert call("job.status", job=cancelled)["status"] == "cancelled"
        assert before == (call("state"), disk.files(file))

        invalid = wait(start(target, "malformed", {}), "failed")
        assert "AboveMaximum" in invalid["error"] and invalid["stagedCount"] == 0
        assert before == (call("state"), disk.files(file))
        pending = start(target, "bake", {"steps": 1}, request={"t": .125}, revision=base+1)
        assert not wait(pending)["stale"]
        preview = call("job.observe", job=pending, request={"t": .5, "width": 420, "height": 235})
        assert preview["preview"] and preview["request"] == {"t": .5, "width": 420}, preview
        assert preview["value"]["result"] == 9.125
        assert call("job.list")["jobs"][-1]["job"] == pending
        assert before == (call("state"), disk.files(file))
        # The provisional number is reused by a real object before adoption.
        temporary = preview["value"]["caption"]
        incoming = root / "external.txt"
        incoming.write_bytes(b"elsewhere")
        assert call("asset.import", path=str(incoming))["id"] == temporary
        stale(pending, False)
        patch(target, "/caption", temporary)
        stale(pending, "/caption")
        call("undo")
        stale(pending, False)
        assert call("job.observe", job=pending)["value"]["caption"] == temporary + 1
        assert create("example.sum", total=temporary) == temporary + 1
        saved = call("job.commit", job=pending)
        assert saved["createdAssets"] == [temporary+2, temporary+3], saved
        report["createdAssets"] = saved["createdAssets"]
        after = call("state")
        assert len(after["assets"]) == 3
        for i, data in zip([temporary, *saved["createdAssets"]], [b"elsewhere", b"proof", b"\x09"]):
            destination = root / f"asset-{i}.bin"
            call("asset.export", id=i, path=str(destination))
            assert destination.read_bytes() == data
        call("undo")
        assert len(call("state")["assets"]) == 1 and call("observe", id=target)["value"]["result"] == 0
        call("redo")
        assert call("state")["assets"] == after["assets"]

        # Even when the only reference is an action argument, an asset read
        # belongs to that job. Removing the file invalidates the proposal.
        sampled = start(target, "inspect", {"sample": temporary})
        assert not wait(sampled)["stale"]
        assert call("job.observe", job=sampled)["value"]["result"] == ord("e")
        call("asset.delete", id=temporary)
        stale(sampled, f"#{temporary}")
        call("undo")
        stale(sampled, False)
        assert call("job.cancel", job=sampled)["status"] == "cancelled"

        # Omitted row keys must not be allocated afresh by each dry run.
        mark = start(target, "append", {})
        wait(mark)
        expected = call("job.observe", job=mark)["value"]["marks"][0]["$id"]
        assert expected and call("job.observe", job=mark)["value"]["marks"][0]["$id"] == expected
        call("job.commit", job=mark)
        assert call("read", id=target, path="/marks/0/$id")["value"] == expected
        report["stableNewRow"] = True

        # Read and write conflicts are independent. Both survive moving a
        # different row, and both clear after undo at a new revision.
        rows = create("demo.rows")
        rev = call("state")["revision"]
        original = call("read", id=rows)["value"]["rows"]
        patch(rows, "/rows", original[::-1])
        copied = start(rows, "copy", {"source": "a", "destination": "b"}, revision=rev)
        assert not wait(copied)["stale"]
        for path, value in (("/rows/@a/level", .3), ("/factor", .25), ("/rows/@b/level", .9)):
            patch(rows, path, value)
            stale(copied, path)
            call("undo")
            stale(copied, False)
        # The retained job must outlive the store's 64-entry revision history.
        for i in range(66):
            patch(rows, "/rows/@a/name", f"左{i}")
        fail("job.start", "StaleRevision", id=rows, name="copy", args={}, revision=rev)
        assert call("job.commit", job=copied)["status"] == "committed"
        final = call("read", id=rows)["value"]["rows"]
        assert final[0]["$id"] == "b" and final[0]["level"] == .4 and final[1]["name"] == "左65"

        # Two upstream hops. Only the positional query depends on row order. A selected
        # row's level affects the data read only, not the order read.
        entries = [{"$id": k, "level": i} for i, k in enumerate(("a", "b"), 1)]
        stations = create("probe.stations", rows=entries)
        meter = create("probe.meter", source=stations, pick="a")
        recorder = create("probe.record", source=meter)
        selected = start(recorder, "save", {"order": False})
        ordered = start(recorder, "save", {"order": True})
        wait(selected)
        wait(ordered)
        patch(stations, "/rows", entries[::-1])
        stale(ordered, "/rows")
        stale(selected, False)
        call("undo")
        patch(stations, "/rows/@a/level", 4)
        stale(selected, "/rows/@a/level")
        stale(ordered, False)
        call("undo")
        patch(meter, "/pick", "b")
        stale(selected, "/pick")
        stale(ordered, False)
        call("undo")
        assert call("job.commit", job=selected)["status"] == "committed"
        assert call("job.commit", job=ordered)["status"] == "committed"

        # Public descriptors and local selection results depend on different
        # fields. An unselected row entering the query invalidates both.
        station = create("matrix.stations", rows=[{"$id": "ridge"},
                         {"$id": "low", "group": "ridge", "metres": 10, "signal": 3},
                         {"$id": "high", "group": "ridge", "metres": 20, "signal": 6}])
        gauge = create("matrix.gauge", source=station)
        local = start(station, "save", {})
        public = start(gauge, "save", {})
        wait(local)
        wait(public)
        for path, value, on_local, on_public in (("/rows/@high/signal", 5, False, False),
                ("/rows/@low/signal", 8, "/rows/@low/signal", False),
                ("/rows/@low/caption", "低", False, "stations"),
                ("/rows/@high/metres", 19, "/rows", "stations")):
            patch(station, path, value)
            stale(local, on_local)
            stale(public, on_public)
            call("undo")
        assert call("job.observe", job=local)["value"]["saved"] == 3
        assert call("job.observe", job=public)["value"]["saved"] == 10

        late = start(target, "bake", {"steps": 8, "mode": "ignore"})
        wait(late, "running")
        assert call("job.discard", job=late)["status"] == "discarded"
        fail("job.status", "MissingJob", job=late)
        closing = start(target, "bake", {"steps": 25, "mode": "ignore"}, output=str(output / "closing"))
        wait(closing, "running")
        call("env.flush")
        final_bytes = disk.files(file)
        call("close")
        try:
            c.call("uninstall", plugin="demo.jobs")
        except ToolError as exc:
            assert "PackageInJob" in str(exc), exc
            report["rejected"].append(exc.payload["err"])
        else:
            raise AssertionError("package unloaded while plugin was still executing")
        space = c.call("open", environment="jobs")["space"]
        assert not call("job.list")["jobs"]
        assert call("observe", id=target)["value"]["result"] == 9.125
        report.update(final_revision=call("state")["revision"], packages=len(archives))
    assert final_bytes == disk.files(file)
    assert set(output.iterdir()) == {dest, race, output / "past"}
    report["fileExport"]["cleanAfterClose"] = True
    return report


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as scratch:
        os.environ["TMPDIR"] = scratch
        root = Path(scratch)
        if len(sys.argv) > 1:
            host = Path(sys.argv[1]).resolve()
        else:
            host = root / "cutrans"
            subprocess.run(["zig", "build-exe", ROOT / "src/host/main.zig", "-lc",
                            "-femit-bin=" + str(host)], check=True)
        if len(sys.argv) > 2:
            runtime = Path(sys.argv[2]).resolve()
        else:
            sys.path.insert(0, str(ROOT / "tools"))
            from freeze import release, compiler
            runtime = Path(os.environ.get("CUTRANS_RUNTIME", release / "Runtime" / compiler)).resolve()
        outcome = check(host, runtime, root)
        result = json.dumps(outcome, ensure_ascii=False, indent=2)
        (Path(os.environ["CUTRANS_PROOF_DIR"]) / "jobs32.json").write_text(result+"\n")
        print(result)
