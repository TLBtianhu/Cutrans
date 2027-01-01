"""Check stable VIEW identity across full restarts, renames and Finder copies."""
import argparse
from contextlib import contextmanager
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import select
import sys
import tempfile
import time
from uuid import UUID

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from frontends.runtime import Peer

MAIN = dict(observer="author", viewId="desk")
SIDE = dict(observer="reviewer", viewId="desk")


def reject(peer, expected, op, **args):
    reply = peer.send(dict(op=op, args=args))
    assert reply.get("err") == expected, reply


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def active(document):
    return document["entries"][document["active"]]


def stamp(path):
    meta = path.stat()
    return meta.st_ino, meta.st_mtime_ns, sha256(path.read_bytes()).hexdigest()


def send(peer, op, **args):
    peer.p.stdin.write(json.dumps(dict(op=op, args=args)).encode() + b"\n")
    peer.p.stdin.flush()


def receive(peer):
    assert select.select([peer.p.stdout], [], [], 5)[0], "command blocked"
    result = json.loads(peer.p.stdout.readline())
    assert "err" not in result, result
    return result


@contextmanager
def hold_publication(folder):
    """Wait for the complete staged JSON while the directory lock prevents publication."""
    lock = os.open(folder, os.O_RDONLY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        before = set(folder.iterdir())

        def staged():
            limit = time.monotonic() + 5
            while time.monotonic() < limit:
                for path in set(folder.iterdir()) - before:
                    data = path.read_bytes()
                    if data.endswith(b"\n"):
                        return json.loads(data)
                time.sleep(.005)
            raise AssertionError(("no pending write", folder))

        yield staged
    finally:
        os.close(lock)


def edit_while_waiting(waiter, author, reader, key, position):
    assert not select.select([waiter.p.stdout], [], [], .05)[0], "premature save acknowledgement"
    send(author, "view.update", **key, position=position)
    receive(author)
    send(reader, "view.read", **key, path="/position")
    actual = receive(reader)["value"]
    assert actual == position and not select.select([waiter.p.stdout], [], [], 0)[0]
    return actual


def blocked_view_write(launch, folder, owner, key, op):
    path = folder / "并行写.view"
    first = op == "view.save"
    snapshot = dict(station="S0" if first else "F0")
    latest = dict(station="S1" if first else "F1")
    if first:
        owner.call("view.create", **key, position=snapshot)
        assert not path.exists()
    old = None if first else stamp(path)
    with Peer(launch, "run", "--attach") as waiter, Peer(launch, "run", "--attach") as reader:
        waiter.call("view.attach", **key)
        reader.call("view.attach", **key)
        with hold_publication(folder) as staged:
            if first:
                send(waiter, "view.save", **key, name=path.stem)
            else:
                send(owner, "view.update", **key, position=snapshot)
                receive(owner)
            pending = staged()
            assert active(pending)["position"] == snapshot
            if not first:
                send(waiter, "view.flush")
            actual = edit_while_waiting(waiter, owner, reader, key, latest)
            assert (stamp(path) if path.exists() else None) == old
        result = receive(waiter)
        if first:
            assert result["autosave"] and result["uid"] == pending["uid"]
    # A disk-only read drains queued writes without staging the live view.
    # This catches a lost edit that an explicit flush might otherwise repair.
    queued = owner.call("view.saved", name=path.stem)["document"]
    assert active(queued)["position"] == latest
    owner.call("view.flush")
    saved = json.loads(path.read_bytes())
    assert saved == queued and saved["uid"] == pending["uid"]
    return dict(staged=snapshot, readBeforeUnlock=actual, persisted=active(saved)["position"],
                autosavedBeforeFinalFlush=True, uid=saved["uid"])


def reopen_write(owner, key, proof):
    owner.call("view.open", **key, name="并行写", autosave=True)
    proof["reopened"] = owner.call("view.read", **key, path="/position")["value"]
    assert proof["reopened"] == proof["readBeforeUnlock"]


def check(host, runtime, root):
    home = root / "profile"
    env = dict(os.environ, CUTRANS_HOME=str(home), CUTRANS_RUNTIME=str(runtime),
               HOME=str(root), CFFIXED_USER_HOME=str(root), TMPDIR=str(root) + "/")
    env.pop("CUTRANS_PROVIDERS", None)
    launch = dict(exe=host, settings=dict(env=env, cwd=root))
    report = dict(executable=sha256(host.read_bytes()).hexdigest(), owners=[], errors=[])
    settings = home / "Settings" / "resume.json"
    views = home / "Views"
    primary = views / "主.view"
    renamed = views / "改名.view"
    decoy = views / "导出.view"
    backup = views / "拷贝.view"

    @contextmanager
    def opened():
        with Peer(launch, "serve") as c:
            if not report["owners"]:
                c.call("env.create", environment="灯光")
            report["owners"].append(c.p.pid)
            s = c.call("open", environment="灯光")["space"]
            assert not c.call("view.list", space=s)["views"]
            yield c, s, dict(MAIN, space=s)

    def saved(name, kind="view"):
        doc = json.loads((views / (name + ".view")).read_bytes())
        assert doc["kind"] == kind and str(UUID(doc["uid"])) == doc["uid"], doc
        return doc

    def resume(c, s, expected, reason=None, profile="local"):
        result = c.call("view.resume", space=s, profile=profile)
        assert [(v["observer"], v["name"]) for v in result["views"]] == expected, result
        warnings = result["warnings"]
        if reason:
            assert len(warnings) == 1 and warnings[0]["code"] == reason, result
            assert warnings[0]["subject"] == "主" and "path" in warnings[0] and "preserved" in warnings[0], result
            report["errors"].extend(warnings)
        else:
            assert not warnings, result
        return result["views"]

    with opened() as (c, s, main):
        baseline = c.call("env.flush", space=s)
        work = home / "Environments" / "灯光"
        original = {p: stamp(p) for p in work.rglob("*") if p.is_file()}
        views.mkdir(exist_ok=True)
        report["view.save"] = blocked_view_write(launch, views, c, main, "view.save")
    with opened() as (c, s, main):
        reopen_write(c, main, report["view.save"])
        report["view.flush"] = blocked_view_write(launch, views, c, main, "view.flush")
        assert report["view.flush"]["uid"] == report["view.save"]["uid"]
    with opened() as (c, s, main):
        reopen_write(c, main, report["view.flush"])
        c.call("view.close", **main)
        for key, label, pos in ((MAIN, "主", "A"), (SIDE, "侧", "B")):
            c.call("view.create", space=s, **key, position=dict(station=pos))
            c.call("view.save", space=s, **key, name=label)
        uid, side = saved("主")["uid"], saved("侧")["uid"]
        c.call("view.save", **main, name="主")
        assert saved("主")["uid"] == uid
        c.call("view.save", **main, name="导出", autosave=False)
        c.call("view.save", **main, name="模板", template=True)
        ids = {uid, side, saved("导出")["uid"], saved("模板", "template")["uid"]}
        assert len(ids) == 4
        record = c.call("view.remember", space=s, items=[MAIN, SIDE])["items"]
        assert [i["uid"] for i in record] == [uid, side]
        reject(c, "DuplicateView", "view.remember", space=s, items=[MAIN, MAIN])

        with (Peer(launch, "run", "--attach") as first, Peer(launch, "run", "--attach") as second,
              Peer(launch, "run", "--attach") as reader):
            for peer in (first, second, reader):
                peer.call("view.attach", **main)
            second.call("view.attach", space=s, **SIDE)
            old = stamp(settings)
            with hold_publication(settings.parent) as staged:
                send(first, "view.remember", space=s, profile="one", items=[MAIN])
                assert staged()[baseline["id"]]["one"] == record[:1]
                send(second, "view.remember", space=s, profile="two", items=[SIDE])
                assert not select.select([second.p.stdout], [], [], .05)[0]
                pos = dict(station="A2")
                report["readBeforeUnlock"] = edit_while_waiting(first, c, reader, main, pos)
                assert stamp(settings) == old
            assert receive(first)["items"] == record[:1]
            assert receive(second)["items"] == record[1:]
        c.call("view.flush")
        assert saved("主")["uid"] == uid and active(saved("主"))["position"] == pos
        profiles = json.loads(settings.read_bytes())[baseline["id"]]
        assert profiles["local"] == record and profiles["one"] == record[:1] and profiles["two"] == record[1:]

    remembered = stamp(settings)
    primary.rename(renamed)
    (views / "侧.view").rename(views / "侧面.view")
    decoy.rename(primary)
    unrelated = stamp(primary)
    manual = saved("改名")
    active(manual)["position"] = dict(station="A3")
    write(renamed, manual)
    side_only = [("reviewer", "侧面")]
    with opened() as (c, s, main):
        resume(c, s, [("author", "改名"), *side_only])
        assert c.call("view.read", **main, path="/position")["value"] == active(manual)["position"]
        c.call("view.update", **main, position=dict(station="A4"))
        resume(c, s, [("author", "改名")], profile="one")
        assert c.call("view.read", **main, path="/position")["value"]["station"] == "A4"
        c.call("view.flush")
    assert stamp(settings) == remembered and stamp(primary) == unrelated
    assert saved("改名")["uid"] == uid and active(saved("改名"))["position"]["station"] == "A4"
    report["renamed"] = dict(name="改名", uid=uid, position=active(saved("改名"))["position"], other="侧面")

    # Even a copy at the original recorded path cannot break the tie.
    primary.rename(decoy)
    renamed.rename(primary)
    clone = saved("主")
    active(clone)["position"] = dict(station="copy")
    write(backup, clone)
    intact = [primary.read_bytes(), backup.read_bytes()]
    with opened() as (c, s, main):
        resume(c, s, side_only, "DuplicateViewUid")
        for name in ("主", "拷贝"):
            reject(c, "DuplicateViewUid", "view.open", **main, name=name, autosave=True)
        c.call("view.open", **main, name="拷贝", autosave=False)
        copy = c.call("view.read", **main)
        assert "name" not in copy and copy["document"]["position"] == active(clone)["position"]
        c.call("view.save", **main, name="独立")
        fresh = saved("独立")["uid"]
        assert fresh not in ids
        report["savedCopy"] = fresh
        c.call("view.update", **main, position=dict(station="independent"))
        # The active instance now points elsewhere. Resuming the old
        # profile attaches to it even though the saved uid is ambiguous.
        resume(c, s, [("author", "独立"), *side_only])
        c.call("view.flush")
    assert stamp(settings) == remembered and [primary.read_bytes(), backup.read_bytes()] == intact
    assert saved("独立")["uid"] == fresh and active(saved("独立"))["position"]["station"] == "independent"

    if os.geteuid():
        mode = primary.stat().st_mode
        try:
            primary.chmod(0)
            with opened() as (c, s, _):
                resume(c, s, side_only, "AccessDenied")
        finally:
            primary.chmod(mode)
        assert [primary.read_bytes(), backup.read_bytes()] == intact
    backup.unlink()
    for reason, bad in (("InvalidViewUid", dict(clone, uid="broken")),
                        ("ViewUidMismatch", saved("导出")), ("FileNotFound", None)):
        primary.unlink()
        if bad:
            write(primary, bad)
        before = primary.read_bytes() if bad else None
        with opened() as (c, s, main):
            resume(c, s, side_only, reason)
            if reason == "InvalidViewUid":
                reject(c, reason, "view.open", **main, name="主")
            assert c.call("env.status", space=s)["revision"] == baseline["savedRevision"]
        assert stamp(settings) == remembered
        assert (primary.read_bytes() if primary.exists() else None) == before

    # Even a valid original name cannot stand in for an absent uid.
    primary.write_bytes(intact[0])
    bad_record = json.loads(settings.read_bytes())
    del bad_record[baseline["id"]]["local"][0]["uid"]
    write(settings, bad_record)
    before = stamp(settings)
    with opened() as (c, s, _):
        resume(c, s, side_only, "InvalidViewUid")
    assert stamp(settings) == before and primary.read_bytes() == intact[0]
    assert work / "environment.json" in original and work / "next" in original
    assert {p: stamp(p) for p in work.rglob("*") if p.is_file()} == original
    report["unchangedEnvironment"] = sorted(str(p.relative_to(work)) for p in original)

    return report


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--release", type=Path, default=Path("."))
    p.add_argument("--host", type=Path)
    p.add_argument("--runtime", type=Path)
    args = p.parse_args()
    host = args.host or next(args.release.glob("Cutrans *.app/Contents/MacOS/cutrans-headless"))
    runtime = args.runtime or args.release / "Runtime/libcutrans-llvm.dylib"
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        report = check(host.resolve(), runtime.resolve(), Path(tmp))
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / "identity42.json"
    write(proof, report)
    print("PASS", proof)


if __name__ == "__main__":
    main()
