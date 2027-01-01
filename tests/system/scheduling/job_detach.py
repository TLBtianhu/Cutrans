"""Exercise real queue cancellation during LLVM preview and adoption."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services

ROOT = Path(__file__).resolve().parents[3]
SDK = Path(os.environ.get("CUTRANS_TEST_SDK", ROOT / "sdk")).resolve()
sys.path.insert(0, str(SDK))
from client import Client, ToolError


# Only pending results are slow. A trace at the *plugin* entry and exit
# lets the test distinguish genuine concurrency from a quick connection.
PROBE = r"""
extern long write(int, const void *, size_t);
#define TRACE(message) write(2,message "\n",sizeof(message))
CTV ct_validate(CT *c, CTV values) {
    if (c->number(c->get(values,"result")) != 0) {
        TRACE("checking");
        usleep(750000);
        TRACE("checked");
    }
    return NULL;
}
CTV ct_render(CT *c, CTV values) {
    if (c->number(c->get(values,"result")) != 0) {
        TRACE("painting");
        usleep(750000);
        TRACE("painted");
        // Both immutable input and the staged asset must remain live,
        // including after cancellation, discard, and closing the space.
        size_t len = 0;
        CTV asset = c->asset(c, c->number(c->get(values,"caption")));
        const void *p = c->data(asset, &len);
        if (!p || len != 5 || memcmp(p, "proof", len))
            return c->fail(c, "lost staged input");
    }
    return values;
}
"""


def run(host, desktop, runtime, work):
    source = shutil.copytree(ROOT / "tests/system/fixtures/jobs.demo", work / "plugin")
    c = source / "plugin.c"
    text = c.read_text()
    c.write_text(text[:text.index("CTV ct_render")] + PROBE + text[text.index("CTV ct_action"):])
    package = work / "test.cti"
    subprocess.run([sys.executable, "-B", SDK / "pack.py", source, package], cwd=work, check=True)
    home = work / "profile"
    env = dict(os.environ, CUTRANS_RUNTIME=str(runtime), CUTRANS_HOME=str(home),
               TMPDIR=str(work) + "/", HOME=str(work))

    prepare_services(host, home, env=env)
    def client(mode="attach"):
        conn = Client(host, home=home, mode=mode)
        conn.env.update(env)
        return conn

    with client("isolated") as setup:
        setup.call("install", path=str(package))
    trace = work / "plugin.log"
    start = time.monotonic()
    snapshot = work / "desktop.png"
    with trace.open("wb") as log:
        app = subprocess.Popen([desktop, "--studio", "--silent", "--nanoui-wait=14",
                                "--nanoui-snapshot=" + str(snapshot)],
                               cwd=work, env=env, stdout=subprocess.PIPE, stderr=log)
    report = {"host": hashlib.sha256(host.read_bytes()).hexdigest(), "cases": []}

    def count(value):
        return trace.read_text(errors="replace").splitlines().count(value)

    def wait(predicate):
        deadline = time.monotonic() + 4
        while not predicate():
            assert app.poll() is None and time.monotonic() < deadline, trace.read_text(errors="replace")
            time.sleep(.008)

    def probe():
        result = subprocess.run([host, "mcp", "--attach"], input=b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n',
                                capture_output=True, env=env, timeout=3)
        return result.returncode == 0

    try:
        wait(probe)
        with client() as a, client() as b, client() as reader, ThreadPoolExecutor(2) as pool:
            s = a.call("blank")["space"]
            item = a.call("create", space=s, plugin="demo.jobs")["id"]
            other_item = a.call("create", space=s, plugin="demo.jobs")["id"]
            base = a.call("state", space=s)

            # Both requests must enter the plugin with the same immutable
            # proposal. Exactly one may publish it, including both its assets.
            job = a.call("job.start", space=s, id=item, name="bake", args={"steps": 1})["job"]
            wait(lambda: reader.call("job.status", space=s, job=job)["status"] == "ready")
            attempts = [pool.submit(client.call, "job.commit", space=s, job=job) for client in (a, b)]
            wait(lambda: count("checking") == 2)
            assert count("checked") == 0 and reader.call("state", space=s) == base
            accepted = []
            for future in attempts:
                try:
                    accepted.append(future.result(timeout=3))
                except ToolError as err:
                    assert err.payload["err"] == "JobNotReady", err
            assert len(accepted) == 1 and accepted[0]["status"] == "committed"
            current = reader.call("state", space=s)
            assert accepted[0]["revision"] == current["revision"] == base["revision"] + 1
            assert set(map(str, accepted[0]["createdAssets"])) == set(current["assets"])
            assert len(current["assets"]) == 2
            report["duplicateAdoption"] = dict(entered=count("checking"), accepted=len(accepted),
                                                 assets=len(current["assets"]))
            reader.call("undo", space=s)
            base = reader.call("state", space=s)
            assert not base["assets"] and base["comps"][str(item)]["values"]["result"] == 0

            for operation, event, end, other, reason in [
                    ("job.observe", "painting", "painted", "patch", None),
                    ("job.observe", "painting", "painted", "job.cancel", "JobNotReady"),
                    ("job.commit", "checking", "checked", "job.discard", "MissingJob"),
                    ("job.observe", "painting", "painted", "close", "MissingSpace")]:
                checks = count("checking")
                # Each race must actually enter the callback. Identical
                # proposals can now reuse both validation and rendered output.
                request_time = len(report["cases"])
                key = a.call("job.start", space=s, id=item, name="bake", args={"steps": 1},
                             request={"t": request_time})["job"]
                scope = dict(space=s, job=key)
                wait(lambda: b.call("job.status", **scope)["status"] == "ready")
                assert reader.call("job.list", space=s)["jobs"][-1]["stagedCount"] == 2
                assert count("checking") == checks, "polling ran ct_validate"
                seen, ended = count(event), count(end)
                request = pool.submit(a.call, operation, **scope)
                wait(lambda: count(event) == seen + 1)
                before = time.monotonic()
                if other == "patch":
                    b.call("patch", space=s, id=other_item, patches=[dict(op="replace", path="/seed", value=7)])
                    base = reader.call("state", space=s)
                    assert base["comps"][str(other_item)]["values"]["seed"] == 7
                elif other == "close":
                    b.call("close", space=s)
                    assert reader.call("env.list")["spaces"] == []
                else:
                    b.call(other, **scope)
                    assert reader.call("state", space=s) == base
                elapsed = (time.monotonic() - before) * 1000
                assert count(end) == ended and not request.done(), (operation, other, elapsed)
                try:
                    response = request.result(timeout=3)
                except ToolError as err:
                    assert err.payload["err"] == reason, (err, reason)
                else:
                    assert reason is None and response["preview"] and response["value"]["result"] == 5
                    assert reader.call("state", space=s) == base
                    b.call("job.discard", **scope)
                assert count(end) == ended + 1
                report["cases"].append(dict(op=operation, callback=event, intervention=other,
                                            changeAndReadbackMs=round(elapsed, 3), rejected=reason))
        assert app.wait(timeout=16) == 0 and snapshot.is_file(), trace.read_text(errors="replace")
        report.update(seconds=round(time.monotonic()-start, 2), window=json.load(app.stdout))
        return report
    finally:
        if app.poll() is None:
            app.terminate()
            app.wait(timeout=6)
        app.stdout.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("host", "desktop", "runtime"):
        parser.add_argument("--" + field, required=True, type=Path)
    params = parser.parse_args()
    signal.alarm(50)
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as directory:
        result = run(params.host.resolve(), params.desktop.resolve(), params.runtime.resolve(), Path(directory))
    output = json.dumps(result, indent=2, ensure_ascii=False)
    (Path(os.environ["CUTRANS_PROOF_DIR"]) / "job-detach.json").write_text(output + "\n")
    print(output)
