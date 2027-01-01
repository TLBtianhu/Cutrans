#!/usr/bin/env python3
"""Exercise the native installer via public MCP against local and HTTP fixtures.

python3 -B tests/system/packages/download.py EXECUTABLE RUNTIME [REPOSITORY] [PACKAGES]
"""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import random
import shutil
import sys
import tempfile
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services
from repository_fixture import publish_weights

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [os.environ.get("CUTRANS_TEST_SDK", str(ROOT / "sdk")), str(ROOT / "tools")]
from client import Client, ToolError
from plugins import repository_cli as repo


def wait(c, expected="ready", timeout=45):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = c.call("download.status")
        assert 0 <= status["bytes"] <= status["total"], status
        if status["status"] != "running":
            assert status["status"] == expected, status
            return status
        time.sleep(.01)
    raise TimeoutError(status)


def start(c, expected="ready", **args):
    state = c.call("download.start", **args)
    assert state["status"] == "running"
    return wait(c, expected)


def refresh(c, source, expected="ready"):
    assert c.call("repository.refresh", path=source)["status"] == "running"
    wait(c, expected)
    return c.call("repository.list")


def check_files(home):
    result = set()
    for note in (home / "Packages").glob("*/*/package.json"):
        receipt = json.loads(note.read_bytes())
        for row in receipt["files"]:
            data = (note.parent / row["path"]).read_bytes()
            assert len(data) == row["size"] and repo.sha(data) == row["sha256"]
        result.add(receipt["name"])
    return result


def run(exe, runtime, factory, packages=None):
    report = {}
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as d, ExitStack() as servers:
        root = Path(d)
        watched = []

        def conn(home):
            client = Client(exe, home=home, mode="isolated")
            client.env.update(HOME=str(root), CFFIXED_USER_HOME=str(root), TMPDIR=str(root) + "/",
                              CUTRANS_RUNTIME=str(runtime), CUTRANS_SOURCE=str(factory))
            prepare_services(exe, home, env=client.env, services="mcp")
            return client

        def serve(path, **opts):
            server = repo.serve(path, port=0, quiet=True, **opts)
            handler = server.RequestHandlerClass
            get = handler.do_GET

            def log_request(req):
                watched.append((req.path, req.headers.get("Range")))
                return get(req)

            handler.do_GET = log_request
            threading.Thread(target=server.serve_forever, daemon=True).start()
            servers.callback(server.server_close)
            servers.callback(server.shutdown)
            return f"http://127.0.0.1:{server.server_port}"

        http = serve(factory)
        index = repo.load(factory)
        rows = {row["name"]: row for row in index["packages"]}
        # A service-only installation restores missing providers without
        # requiring the user to reinstall the GUI or opening an environment.
        desk = root / "desktop"
        with conn(desk) as c:
            refresh(c, http)
            gui = rows["ct.gui"]
            assert gui["requires"] == ["ct.timeline"] and set(gui["uses"]) == {"canvas", "schema"}, gui
            assert start(c, plugin="ct.gui")["installed"] == 4
            assert check_files(desk) == {"ct.mcp", "ct.gui", *gui["requires"], *gui["installWith"].values()}
            c.call("uninstall", plugin="ct.ui.canvas")
            unavailable = c.call("service.list", service="gui")
            provider, = unavailable["providers"]
            assert not unavailable["services"] and not provider["available"] and provider["enabled"], unavailable
            assert provider["error"] == "MissingService" and "canvas" in provider["detail"], provider
        with conn(desk) as c:
            refresh(c, http)
            restored = start(c, plugin="ct.gui", digest=gui["digest"])
            assert restored["installed"] == 1, restored
            enabled = c.call("service.list", service="gui")
            assert enabled["services"] == [dict(service="gui", name="ct.gui")] and enabled["providers"][0]["selected"]
            report["desktopService"] = dict(missing=unavailable, repaired=enabled, installed=restored["installed"])
        home = root / "first"
        with conn(home) as c:
            assert c.call("download.status")["status"] == "idle"
            assert len(refresh(c, http)["packages"]) == len(rows)
            result = start(c, plugin="ct.edit")
            names = check_files(home) - {"ct.mcp"}
            assert result["installed"] == len(names) and names == {"ct.edit", *rows["ct.edit"]["requires"]}
            assert result["bytes"] == result["total"] == sum(rows[name]["bytes"] for name in names)
            assert start(c, plugin="ct.edit")["installed"] == 0
            assert start(c, plugin="ct.edit", digest="0" * 64, expected="failed")["error"] == "MissingPackageVersion"
            c.call("uninstall", plugin="ct.curve", digest=rows["ct.curve"]["digest"], force=True)
            assert start(c, plugin="ct.edit", digest=rows["ct.edit"]["digest"])["installed"] == 1
            report["repaired_dependency"] = True
            report["http"] = {"catalog": len(rows), "installed": sorted(names), "bytes": result["total"]}
            c.call("env.create", environment="剪辑")
            space = c.call("open", environment="剪辑")["space"]
            assert c.call("create", space=space, plugin="ct.edit")["id"] == 1
            c.call("env.flush", space=space)
            c.call("close", space=space)
            env = home / "Environments/剪辑/environment.json"
            before = env.read_bytes()
            c.call("uninstall", plugin="ct.edit", digest=rows["ct.edit"]["digest"], force=True)
            assert start(c, environment="剪辑")["installed"] == 1
            assert env.read_bytes() == before and start(c, environment="剪辑")["installed"] == 0
            assert c.call("open", environment="剪辑")["space"]
            report["restored_environment"] = True

        with conn(home) as c:
            assert c.call("repository.list")["source"] == http
            assert refresh(c, str(root / "missing-source"), expected="failed")["packages"] == []
            assert refresh(c, "")["source"] == str(factory)
            assert not (home / "Settings/sources.json").exists()
            report["source_reset"] = True

        entry = json.loads((factory / "packages/ct.mixer.json").read_bytes())["releases"][0]
        bad = serve(factory, bad=(entry["files"][0]["parts"][0]["object"],))
        broken = root / "corrupt"
        with conn(broken) as c:
            refresh(c, bad)
            assert start(c, plugin="ct.mixer", expected="failed")["error"] == "PartDigestMismatch"
            assert check_files(broken) == {"ct.mcp"}
            refresh(c, bad + "\n" + http)
            assert start(c, plugin="ct.mixer")["installed"] > 0 and "ct.mixer" in check_files(broken)
            report["bad_mirror_fallback"] = True

        local = root / "local"
        with conn(local) as c:
            folder = next((home / "Packages/ct.media").iterdir())
            cti = next((home / "Packages/ct.curve").glob("*/*.cti"))
            missing = str(root / "missing.cti")
            result = start(c, paths=[str(folder), missing, str(cti)], expected="failed")
            assert result["installed"] == 2 and missing in result["message"]
            assert check_files(local) == {"ct.mcp", "ct.media", "ct.curve"}
            assert start(c, path=str(cti))["installed"] == 0
            assert start(c, path=str(folder))["installed"] == 0
            report["mixed_local_batch"] = True

        if packages:
            paths = sorted(str(p.parent) for p in packages.glob("*/*/package.json"))
            assert paths
            batch = root / "batch"
            # Kill the worker while it owns a private receipt tree. No
            # package can have been published before the owner pumps again.
            with conn(batch) as c:
                c.call("download.start", paths=paths)
                deadline = time.monotonic() + 5
                while not list((batch / "Downloads").glob(".prepare-*/0/package.json")):
                    assert time.monotonic() < deadline
                    time.sleep(.005)
                c.process.kill()
                c.process.wait()
            assert check_files(batch) == {"ct.mcp"}
            stale = list((batch / "Downloads").glob(".prepare-*"))
            assert stale
            other = batch / "Downloads" / (".prepare-" + "1" * 32)
            other.mkdir()
            with conn(batch) as c:
                t = time.monotonic()
                result = start(c, path=str(packages))
                assert all(not p.exists() for p in stale) and other.is_dir()
                report["killed_worker_recovered"] = True
                report["local_batch"] = {"packages": len(paths), "seconds": round(time.monotonic() - t, 3)}
                assert result["unit"] == "package" and result["total"] == len(paths)
                assert result["installed"] == len(paths) - 1  # ct.mcp provided the active connection
                assert result["plugin"] and len(check_files(batch)) == len(paths)
            with conn(batch) as c:
                assert len(c.call("plugins")["plugins"]) == len(paths)

        fixture = root / "model"
        source = root / "weights"
        source.mkdir()
        data = random.Random(2026).randbytes(1536 * 1024)
        (source / "weights.bin").write_bytes(data)
        part = repo.sha(data)
        weights = publish_weights(fixture, source)
        old = repo.load(fixture)["packages"][0]["digest"]
        slow = serve(fixture, slow=1)
        resume = root / "resume"
        with conn(resume) as c:
            refresh(c, slow)
            assert c.call("download.start", plugin=weights)["plugin"] == weights
            t = time.monotonic()
            while (state := c.call("download.status"))["bytes"] < 65536:
                assert state["status"] == "running" and time.monotonic() - t < 8
                time.sleep(.01)
            try:
                c.call("download.start", plugin=weights)
            except ToolError as e:
                assert e.payload["err"] == "DownloadInProgress", e
            else:
                raise AssertionError("A second task replaced the running one")
            t = time.monotonic()
            c.call("env.list")
            report["other_call_ms"] = round((time.monotonic() - t) * 1e3, 2)
            assert c.call("download.cancel")["status"] == "running"
            wait(c, "cancelled")
            partial = (resume / "Downloads" / (part + ".part")).stat().st_size
            assert 0 < partial < len(data) and check_files(resume) == {"ct.mcp"}
        with conn(resume) as c:
            attempts = len(watched)
            refresh(c, serve(fixture, drop=1))
            start(c, plugin=weights)
            ranges = [rng for url, rng in watched[attempts:] if url.endswith(part)]
            assert len(ranges) > 1 and ranges[0] == f"bytes={partial}-", ranges
            assert check_files(resume) == {"ct.mcp", weights}
            assert not list((resume / "Downloads").glob("*.part"))
            report["resume"] = {"partial": partial, "ranges": ranges}
            stale = root / "old"
            shutil.copytree(fixture, stale)
            publish_weights(fixture, source, "改说明，不改模型")
            assert refresh(c, f"{stale}\n{fixture}")["serial"] == 2
            result = start(c, plugin=weights)
            assert result["reused"] == len(data) and result["bytes"] < 1024
            assert len(list((resume / "Packages" / weights).iterdir())) == 2
            report["reused_bytes"] = result["reused"]

        with conn(root / "pin") as c:
            refresh(c, str(fixture))
            assert start(c, plugin=weights, digest=old)["installed"] == 1
            note = next((root / "pin/Packages" / weights).glob("*/package.json"))
            assert json.loads(note.read_bytes())["digest"] == old
            report["old_digest"] = True

        # Recreate all integrity hashes to test the actual relative-path check.
        record = fixture / "packages" / (weights + ".json")
        details = json.loads(record.read_bytes())
        details["releases"][0]["files"][1]["path"] = "files/../../escaped"
        repo.write(record, repo.encode(details))
        index = repo.load(fixture)
        index["packages"][0]["details"] = repo.sha(record.read_bytes())
        repo.write(fixture / "index.json", repo.encode(index))
        with conn(root / "invalid") as c:
            refresh(c, str(fixture))
            assert start(c, plugin=weights, expected="failed")["error"] == "InvalidPackagePath"
            assert not list(root.rglob("escaped"))
            report["path_rejected"] = True

    print(json.dumps(report, ensure_ascii=False, indent=2))
    if proof := os.environ.get("CUTRANS_PROOF_DIR"):
        (Path(proof) / "download.json").write_bytes(repo.encode(report))


if __name__ == "__main__":
    run(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(),
        Path(sys.argv[3]).resolve() if len(sys.argv) > 3 else ROOT / "dev/sources/main",
        Path(sys.argv[4]).resolve() if len(sys.argv) > 4 else None)
