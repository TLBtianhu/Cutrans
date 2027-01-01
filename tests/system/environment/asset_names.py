"""Exercise persisted file names against the signed runtime, with no host imports."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services


ROOT = Path(__file__).resolve().parents[3]
LABEL = "素材后缀与发号"
HIGHEST = 9_007_199_254_740_991


def check(release, work):
    sys.path.insert(0, str(release / "SDK"))
    from client import Client
    binary = release / "Cutrans 0.49.app/Contents/MacOS/cutrans-headless"
    frozen = json.loads((release / "frozen.json").read_bytes())
    assert sha256(binary.read_bytes()).hexdigest() == frozen["headless"]
    subprocess.run(["/usr/bin/codesign", "--verify", "--strict", binary], check=True)
    home = work / "home"
    root = home / "Environments" / LABEL
    next_file = root / "next"
    files, comps, reopened, removed = {}, set(), [], []
    trace = []

    prepare_services(binary, home)
    def start():
        session = Client(binary, home=home, mode="isolated")
        session.env.update(HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work)+"/")
        session.env.pop("CUTRANS_RUNTIME", None)
        return session

    def call(op, **kwargs):
        return c.call(op, space=space, **kwargs)

    def next_id():
        return int(next_file.read_text())

    def flush(label):
        status = call("env.flush")
        assert not status["pending"] and not status["error"], status
        table = json.loads((root / "environment.json").read_bytes())
        assert status["revision"] == status["savedRevision"] == table["revision"]
        trace.append(dict(step=label, revision=status["revision"], next=next_id()))
        return table

    def add(suffix, expected):
        i = next_id()
        source = work / (f"测试 {i} 号" + suffix)
        data = bytes([i % 255, len(suffix), 0xAB])
        source.write_bytes(data)
        item = call("asset.import", path=str(source))
        assert i == item["id"] and next_id() == i + 1
        source.unlink()  # All further reads use the environment's own copy.
        rel = f"Assets/{i}.{expected}"
        files[i] = dict(title=source.name, file=rel, size=len(data), sha256=sha256(data).hexdigest())
        assert flush("import " + rel)["assets"][str(i)] == files[i]
        assert (root / rel).read_bytes() == data
        return i

    def compose():
        i = next_id()
        item = call("create", plugin="ct.score.sheet", values={})
        assert i == item["id"] and next_id() == i + 1
        comps.add(i)
        assert str(i) in flush(f"create {i}.cut")["compositions"]
        return i

    def verify(label):
        table = flush(label)
        assert table["assets"] == {str(i): entry for i, entry in files.items()}
        assert set(table["compositions"]) == {str(i) for i in comps}
        for i, entry in files.items():
            export = work / f"{label}-{i}.bin"
            call("asset.export", id=i, path=str(export))
            assert entry["sha256"] == sha256(export.read_bytes()).hexdigest()
            assert export.read_bytes() == (root / entry["file"]).read_bytes()
        for i in comps:
            assert call("read", id=i)["value"]["notes"] == []
            assert (root / "Compositions" / f"{i}.cut").is_file()
        reopened.append(dict(label=label, assets=len(files), compositions=len(comps), next=next_id()))

    def remove(i, is_asset):
        path = root / (files[i]["file"] if is_asset else f"Compositions/{i}.cut")
        data, highwater = path.read_bytes(), next_id()
        section = "assets" if is_asset else "compositions"
        call("asset.delete" if is_asset else "delete", id=i)
        assert str(i) not in flush(f"delete {i}")[section] and not path.exists()
        call("undo")
        assert str(i) in flush(f"undo {i}")[section] and path.read_bytes() == data
        call("redo")
        assert str(i) not in flush(f"redo {i}")[section] and not path.exists()
        assert next_id() == highwater
        removed.append(path.name)
        if is_asset:
            del files[i]
        else:
            comps.remove(i)

    with start() as c:
        c.call("install", path=str(release / "Plugins/ct.score.sheet.cti"))
        c.call("env.create", environment=LABEL)
        space = c.call("open", environment=LABEL)["space"]
        assert next_id() == 1
        # This three-byte, single-digit case exhausted a fixed allocator before.
        voice = add(".ctdata", "ctdata")
        for length in range(1, 9):
            suffix = "AbC45FGH"[:length]
            add("." + suffix, suffix.lower())
        short = compose()
        assert short == 10
        for suffix in ("", ".tooLong99", ".声音", ".bad-ext"):
            add(suffix, "bin")
        other = add(".part.CtDaTa", "ctdata")
    with start() as c:
        space = c.call("open", environment=LABEL)["space"]
        verify("short")
        for i in (voice, 9, other):
            remove(i, True)
        remove(short, False)
        assert compose() == 16
        assert add(".WAV", "wav") == 17

    # No process owns this disposable test environment. Advance its high-water
    # mark once, to exercise the longest valid names without trillions of imports.
    next_file.write_text(f"{HIGHEST-4}\n")
    with start() as c:
        space = c.call("open", environment=LABEL)["space"]
        verify("before-wide")
        big = add(".ABC45678", "abc45678")
        wide = compose()
        assert (big, wide) == (HIGHEST-4, HIGHEST-3)
    with start() as c:
        space = c.call("open", environment=LABEL)["space"]
        verify("wide")
        remove(big, True)
        remove(wide, False)
        assert compose() == HIGHEST-2
        assert add(".CTDATA", "ctdata") == HIGHEST-1
    with start() as c:
        space = c.call("open", environment=LABEL)["space"]
        verify("full")
        assert next_id() == HIGHEST
    return dict(version=frozen["version"], headless=frozen["headless"], reopened=reopened,
                removedWithUndoRedo=removed, steps=trace)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    sys.path.insert(0, str(ROOT / "tools"))
    from freeze import release as current_release
    parser.add_argument("--release", type=Path, default=current_release)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as temp:
        result = check(args.release.resolve(), Path(temp))
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / "asset-names35.json"
    proof.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(result["version"], "asset filename roundtrips", result["reopened"], proof)
