"""Cancel a shared instance builder with three live MCP waiters.

Use the independent author's unchanged package, drawing oracle and server
fixture. A development run can supply --headless with an explicit binary.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


AUTHOR = Path(__file__).resolve().parents[2] / "authors/cold_start"
sys.path.insert(0, str(AUTHOR))
import verify as author


def exercise():
    with author.pair() as (leader, second, target), ExitStack() as extra, ThreadPoolExecutor(3) as workers:
        peers = [second]
        for _ in range(2):
            peers.append(extra.enter_context(author.Client(author.host, home=author.tmp / "server", mode="attach")))
        job = leader.call("runtime.prepare", **target, request={"x": 40})
        author.constructing(leader)
        requests = [{"x": x} for x in (41, 42, 43)]
        reads = [workers.submit(peer.call, "observe", **target, request=r)
                 for peer, r in zip(peers, requests)]
        before = author.wait_until(lambda: author.resources(leader),
                                   lambda r: r["waiting"] == len(peers) or any(f.done() for f in reads))
        assert before["waiting"] == 3 and before["creating"] == 1 and before["leases"] == 0, before
        assert before["creatingBytes"] == author.ATLAS_BYTES and before["requests"] == 4, before
        leader.call("job.cancel", space=target["space"], job=job["job"])
        # Observe exactly once per reader. A manual retry would hide the defect.
        values = [author.check(f.result(timeout=20), r) for f, r in zip(reads, requests)]
        state = author.terminal(leader, target, job)
        assert state["status"] == "cancelled"
        after = author.released(leader)
        assert after["cancelled"] == 1 and after["failures"] == 0 and after["creates"] == 1, after
        assert after["requests"] == 4 and after["hits"] == 2 and not after["rejected"], after
        assert after["peakBytes"] == after["idleBytes"] == author.ATLAS_BYTES, after
        trimmed = leader.call("runtime.trim", instances="all")
        assert trimmed["bytes"] == 0 and trimmed["destroys"] == 1 and not trimmed["entries"]
        assert leader.call("read", **target)["revision"] == 1
        return dict(before=author.counters(before), after=author.counters(after),
                    trimmed=author.counters(trimmed), requests=requests, values=values)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, required=True, help="frozen SDK, Plugins and application")
    parser.add_argument("--headless", type=Path, help="development binary for preflight only")
    args = parser.parse_args()
    release = args.release = args.release.resolve(strict=True)
    sdk = release / "SDK"
    sys.path.insert(0, str(sdk))
    from client import Client, install_services

    app, = release.glob("*.app")
    author.host = (args.headless or app / "Contents/MacOS/cutrans-headless").resolve(strict=True)
    author.Client, author.install_services, author.args = Client, install_services, args
    for name in ("CUTRANS_INSTANCE_BYTES", "CUTRANS_INSTANCE_IDLE_MS", "CUTRANS_PROVIDERS", "CUTRANS_RUNTIME"):
        os.environ.pop(name, None)
    if args.headless:
        os.environ["CUTRANS_RUNTIME"] = str(release / "Runtime/libcutrans-llvm.dylib")
    else:
        assert author.digest(author.host) == json.loads((release / "frozen.json").read_bytes())["headless"]

    sources = author.verify_sources()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as directory:
        author.tmp = Path(directory)
        os.environ.update(HOME=directory, CFFIXED_USER_HOME=directory,
                          TMPDIR=directory + "/", CUTRANS_HOME=str(author.tmp / "unused"))
        author.pkg = author.tmp / (author.NAME + ".cti")
        subprocess.run([sys.executable, "-B", sdk / "pack.py", AUTHOR / author.NAME, author.pkg],
                       cwd=directory, check=True, timeout=120)
        result = exercise()
        result.update(development=bool(args.headless), sources=sources, headlessSha256=author.digest(author.host),
                      ctiSha256=author.digest(author.pkg))
        name = "instance-handoff-dev.json" if args.headless else "instance-handoff.json"
        path = Path(os.environ["CUTRANS_PROOF_DIR"]) / name
        path.write_text(json.dumps(result, indent=2))
        print(path, result["after"], result["values"])


if __name__ == "__main__":
    main()
