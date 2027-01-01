"""Exercise slow environment validators while editing a live desktop from independent clients."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services


SDK = Path(os.environ.get("CUTRANS_TEST_SDK", Path(__file__).resolve().parents[3] / "sdk")).resolve()
sys.path.insert(0, str(SDK))
from client import Client, ToolError

SOURCE = r"""
#include "Cutrans.h"
extern int usleep(unsigned int);
extern char *getenv(const char *);
extern long write(int, const void *, size_t);
CTV ct_validate(CT *c, CTV v) {
    if (c->number(c->get(v,"slow")) && getenv("CUTRANS_PROBE_WAIT")) {
        write(2, "validation begin\n", 17);
        for (int i=0; i<50; i++) usleep(100000);
        write(2, "validation end\n", 15);
    }
    return NULL;
}
CTV ct_render(CT *c, CTV v) { return v; }
"""


def seed(c, work, name, bundled=False):
    source = work / name
    source.mkdir()
    fmt = name + ".output"
    manifest = dict(abi=49, name=name, title=name, projection=fmt, formats={fmt: dict(present="value")},
                    schema=dict(type="object", fields=dict(level=dict(type="integer"), slow=dict(type="integer"))))
    (source / "plugin.c").write_text(SOURCE)
    (source / "plugin.json").write_text(json.dumps(manifest))
    package = work / (name + ".cti")
    subprocess.run([sys.executable, "-B", SDK / "pack.py", source, package], check=True)
    c.call("install", path=str(package))
    for title in (["bundle"] if bundled else ["edit", "slow"]):
        c.call("env.create", environment=title)
        space = c.call("open", environment=title)["space"]
        c.call("create", space=space, plugin=name, values=dict(slow=int(title != "edit")))
        if bundled:
            c.call("env.export", space=space, path=str(work / "archive"), includePackages=True)
        c.call("close", space=space)


def check(desktop, host, runtime, work):
    home = work / "home"
    env = dict(os.environ, HOME=str(work), TMPDIR=str(work) + "/", CUTRANS_RUNTIME=str(runtime),
               CUTRANS_HOME=str(home))

    def client(mode="attach", profile=home):
        prepare_services(host, profile, env=env)
        c = Client(host, home=profile, mode=mode)
        c.env.update(env, CUTRANS_HOME=str(profile))
        return c

    with client("isolated") as c:
        seed(c, work, "test.validation")
    with client("isolated", work / "donor") as c:
        seed(c, work, "test.unpublished", True)
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    report = []
    trace = work / "events.log"
    env["CUTRANS_PROBE_WAIT"] = "1"
    with trace.open("w") as log:
        app = subprocess.Popen([desktop, "--studio", "--silent", "--environment", "edit", "--id", "1",
                                "--nanoui-wait=40", f"--nanoui-snapshot={proof / 'environment-stall.png'}"],
                               env=env, cwd=work, stdout=subprocess.PIPE, stderr=log)
    try:
        deadline = time.monotonic() + 10
        while True:
            if subprocess.run([host, "mcp", "--attach"], input=b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n',
                              env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).returncode == 0:
                break
            assert app.poll() is None and time.monotonic() < deadline
            time.sleep(.05)
        with client() as owner, client() as other, client() as writer, client() as reader, ThreadPoolExecutor(2) as pool:
            edit = reader.call("open", environment="edit")["space"]

            def events(name):
                return trace.read_text().count("validation " + name)

            def overlap(op, during=None, expected_error=None, **kwargs):
                count = len(report) + 1
                future = pool.submit(owner.call, op, **kwargs)
                deadline = time.monotonic() + 7
                while events("begin") < count:
                    if future.done():
                        raise AssertionError((op, future.result()))
                    assert time.monotonic() < deadline, op
                    time.sleep(.005)
                started = time.monotonic()
                joining = during() if during else None
                sent = time.monotonic()
                patch = [dict(op="replace", path="/level", value=count)]
                revision = writer.call("patch", space=edit, id=1, patches=patch)["revision"]
                read = reader.call("read", space=edit, id=1, path="/level")
                elapsed = time.monotonic() - sent
                assert read["value"] == count and read["revision"] == revision
                assert events("end") == count - 1 and not future.done(), (op, read)
                try:
                    answer = future.result(timeout=8)
                except ToolError as error:
                    assert expected_error and error.payload["err"] == expected_error, error
                    answer = None
                else:
                    assert not expected_error
                if joining:
                    assert joining.result(timeout=2) == answer
                ms = (time.monotonic() - started) * 1000
                assert ms > 4800 and events("begin") == events("end") == count
                report.append(dict(op=op, revision=revision, writeReadMs=round(elapsed*1000, 3),
                                   blockedMs=round(ms, 3), error=expected_error))
                return answer

            slow = overlap("open", lambda: pool.submit(other.call, "open", environment="slow"),
                           environment="slow")["space"]
            assert len(reader.call("env.list")["spaces"]) == 2
            result = overlap("env.copy", space=edit, **{"from": slow, "roots": [1]})
            assert result["ids"] == [2] and reader.call("read", space=edit, id=1, path="/level")["value"] == 2
            assert reader.call("read", space=edit, id=2, path="/slow")["value"] == 1
            def close_source():
                other.call("close", space=slow)

            overlap("env.copy", close_source, "MissingSpace", space=edit, **{"from": slow, "roots": [1]})
            assert reader.call("state", space=edit)["next"] == 3
            overlap("env.export", path=str(work / "export"), environment="slow")

            def installed():
                return "test.unpublished" in {m["name"] for m in other.call("plugins")["plugins"]}

            def unpublished():
                assert not installed() and "arrival" not in other.call("env.list")["environments"]

            def claim_target():
                other.call("env.create", environment="claimed")

            overlap("env.import", claim_target, "PathAlreadyExists", path=str(work / "archive"), environment="claimed")
            assert not installed()
            claimed = other.call("open", environment="claimed")["space"]
            assert not other.call("state", space=claimed)["comps"]
            overlap("env.import", unpublished, path=str(work / "archive"), environment="arrival")
            assert installed()
            assert "arrival" in other.call("env.list")["environments"]
        assert app.wait(timeout=13) == 0
        final = json.load(app.stdout)
        assert final["revision"] == 8, final
        digests = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (desktop, host, runtime)}
        return dict(checks=report, duplicateOpenShared=True, importHiddenUntilPublish=True,
                    concurrentDestinationPreserved=True, binaries=digests, window=final)
    finally:
        if app.poll() is None:
            app.terminate()
            app.wait(timeout=12)
        print(trace.read_text()[-2000:], file=sys.stderr)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        result = check(*(Path(arg).resolve() for arg in sys.argv[1:]), Path(tmp))
        (Path(os.environ["CUTRANS_PROOF_DIR"]) / "environment-stall.json").write_text(json.dumps(result, indent=2))
        print(json.dumps(result, ensure_ascii=False))
