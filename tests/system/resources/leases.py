"""Synchronized race checks for public resource and data paths.

Loaded by resource_busy.py, and by resource_suite.py against the frozen build.
The hold point occurs inside the plugin on the desktop. No timing guesses.
"""
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from resources.resource_choices import ToolError, obj, pack


SOURCE = r"""
#include "Cutrans.h"
#include <stdlib.h>
#include <stdio.h>
#include <unistd.h>
#include <poll.h>
#include <pthread.h>
static int hold(void) {
    struct pollfd p = {atoi(getenv("CT_LEASE_TEST")), POLLIN, 0};
    char ch;
    return write(p.fd, "R", 1) == 1 && poll(&p, 1, 5000) == 1 &&
           read(p.fd, &ch, 1) == 1 && ch == 'X';
}
static int sample(const char *path) {
    if (!path) return -1;
    FILE *f=fopen(path,"rb");
    if (!f) return -2;
    int n=fgetc(f);
    fclose(f);
    return n;
}
typedef struct {
    CTCompletion done;
    pthread_t thread;
    FILE *input;
    int started;
} Job;
static void *pump(void *raw) {
    Job *j = raw;
    j->done.finish(j->done.token, fgetc(j->input)=='b' ? NULL : "wrong second byte");
    // The worker has signalled completion but the join has not returned.
    hold();
    return NULL;
}
static void start(void *raw, CTCompletion done) {
    Job *j=raw;
    j->done=done;
    j->started=pthread_create(&j->thread,NULL,pump,j)==0;
    if (!j->started) done.finish(done.token, "thread creation failed");
}
static void cleanup(void *raw) {
    Job *j=raw;
    if (j->started) pthread_join(j->thread,NULL);
    fclose(j->input);
    free(j);
}
static void drop(void *raw) {
    hold();
    fclose((FILE *)raw);
}
CTV ct_render(CT *c, CTV input) {
    int mode = (int)c->number(c->get(input,"mode"));
    if (mode==4 || mode==5) {
        const char *name=c->file(c,"test.ground","model.bin");
        FILE *file=name ? fopen(name,"rb") : NULL;
        if (!file) return c->fail(c,"missing model");
        CTV output=c->object(c);
        c->put(c,output,"first",c->num(c,fgetc(file)));
        if (mode==5) {
            if (!c->resource(c,"sample.input",file,2,drop,NULL)) { fclose(file); return NULL; }
            return output;
        }
        Job *job=calloc(1,sizeof(Job));
        if (!job) { fclose(file); return c->fail(c,"allocation failed"); }
        job->input=file;
        CTV result=c->pending(c,output,job,start,cleanup);
        if (!result) cleanup(job);
        return result;
    }
    const char *path = mode==1 || mode==3 ? c->file(c,"test.ground","model.bin") : NULL;
    if (!hold()) return c->fail(c,"barrier timed out");
    if (mode==2) path = c->file(c,"test.ground","model.bin");
    CTV out = c->object(c);
    c->put(c, out, "first", c->num(c,sample(path)));
    return out;
}
CTV ct_action(CT *c, const char *action, CTV values, CTV args) {
    const char *path= NULL;
    if (c->number(c->get(args,"read"))) path=c->file(c,"test.ground","model.bin");
    if (!hold()) return c->fail(c,"barrier timed out");
    CTV out=c->clone(c,values);
    c->put(c,out,"first",c->num(c,sample(path)));
    return out;
}
"""


def fixtures(tmp):
    mode = dict(type="integer")
    hold = pack(tmp, dict(abi=49, name="test.hold", title="读取中", schema=obj(mode=mode, first=mode),
                          data=["test.ground"], actions={"take": dict(title="读取", background=True,
                          args=obj(read=dict(type="boolean")))},
                          formats={"test.hold": dict(present="value")}, projection="test.hold"), code=SOURCE)
    other = tmp / "other"
    other.mkdir()
    payload = other / "data"
    payload.mkdir()
    (payload / "model.bin").write_bytes(b"xy")
    changed = pack(other, dict(abi=49, name="test.ground", title="另一版"), payload=payload)
    receipt = Path(changed) / "package.json"
    receipt.write_text(json.dumps(dict(json.loads(receipt.read_text()), release=2)))
    return hold, changed


def exercise(a, b, worker, channel, ground, changed, occupied, result):
    space = a.call("blank")["space"]

    def make(mode):
        return a.call("create", space=space, plugin="test.hold", values=dict(mode=mode))["id"]

    def barrier(mode, body, stale=False):
        target = make(mode)
        future = worker.submit(a.call, "observe", space=space, id=target, stats=True)
        assert channel.recv(1) == b"R"
        try:
            body()
        finally:
            channel.sendall(b"X")
        try:
            value = future.result(timeout=3)["value"]["first"]
        except ToolError as exc:
            assert stale and exc.payload["err"] == "StaleInput", exc
            return exc.payload["err"]
        assert not stale, "stale request read the replacement"
        return value

    def remove():
        b.call("uninstall", plugin="test.ground")

    def install(path=ground):
        b.call("install", path=path)

    # An untouched dependency can be removed despite a slow calculation.
    result["unused"] = barrier(0, remove)
    assert result["unused"] == -1
    install()
    # The path is obtained before the hold, and opened only afterwards.
    result["borrowed"] = barrier(1, lambda: occupied(b, "lease"))
    assert result["borrowed"] == ord("a") and "test.ground@" in result["lease"]
    assert barrier(4, lambda: occupied(b, "until_join")) == ord("a")
    assert barrier(5, lambda: occupied(b, "until_release")) == ord("a")

    def refresh():
        install(changed)
        # Newest version is free, older is leased. A multi-version removal
        # must roll back reservations before any receipt is deleted.
        occupied(b, "old_version_lease")
        rows = [p for p in b.call("library")["packages"] if p["name"] == "test.ground"]
        assert len(rows) == 2, rows
        result["held_versions"] = [row["digest"][:8] for row in rows]

    result["changed_while_open"] = barrier(1, refresh, stale=True)
    assert barrier(1, lambda: None) == ord("x")
    remove()
    install()

    def replace():
        remove()
        install(changed)

    result["retired_before_open"] = barrier(2, replace, stale=True)
    result["replacement"] = barrier(1, lambda: occupied(b, "replacement_lease"))
    assert result["replacement"] == ord("x")
    remove()
    install()
    # An observed absence changing into a new install invalidates the answer.
    remove()
    result["installed_after_miss"] = barrier(3, install, stale=True)

    def start(read):
        target = make(0)
        job = a.call("job.start", space=space, id=target, name="take", args=dict(read=read))
        assert channel.recv(1) == b"R"
        try:
            if read:
                occupied(b, "active_job")
            else:
                remove()
        finally:
            channel.sendall(b"X")
        q = dict(space=space, job=job["job"])
        until = time.monotonic() + 3
        while True:
            record = b.call("job.status", **q)
            if record["status"] == "ready":
                assert not record["stale"], record
                return q
            assert record["status"] == "running" and time.monotonic() < until, record
            time.sleep(.01)

    idle = start(False)
    a.call("job.commit", **idle)
    result["unread_job_committed"] = True
    install()
    ready = start(True)
    # After computation the proposal retains evidence but no file lock.
    remove()
    status = a.call("job.status", **ready)
    assert status["stale"] and "test.ground" in status["staleReason"], status
    result["ready_after_removal"] = status["staleReason"]
    try:
        a.call("job.commit", **ready)
    except ToolError as exc:
        assert exc.payload["err"] == "StaleJob", exc
    else:
        raise AssertionError("adopted a stale job")
    install(changed)
    assert b.call("job.status", **ready)["stale"]
    remove()
    install()
    assert not a.call("job.status", **ready)["stale"]
    a.call("job.commit", **ready)
    result["adopted_after_exact_restore"] = True
    remove()
