"""Pack the independent editor and exercise it through two real MCP connections."""
import argparse
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


NAME = "author.garden"
EDITOR = NAME + "/tanks"
HERE = Path(__file__).resolve().parent
VALUES = {
    "beds": [
        {"$id": key, "name": "菜圃", "water": water,
         "plants": [{"$id": "seed", "name": crop}, {"$id": key + "_2", "name": "第二株"}]}
        for key, water, crop in (("west", 35, "紫苏"), ("east", 85, "薄荷"))
    ],
    "pots": [{"$id": "west", "name": "窗台"}, {"$id": "east", "name": "台阶"}],
}


def settings(bed, plant="", *, grid=True):
    return dict(bed=bed, plant=plant, pot="west", grid=grid)


@contextmanager
def runtime(host, home):
    proc = subprocess.Popen([host, "serve"], text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            env=dict(os.environ, CUTRANS_HOME=str(home)))
    try:
        proc.stdin.write(json.dumps(dict(op="service.list", args={})) + "\n")
        proc.stdin.flush()
        assert "services" in json.loads(proc.stdout.readline())
        yield
    finally:
        proc.stdin.close()
        proc.stdout.close()
        try:
            status = proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            raise
        assert status == 0, status


def sample(client, key, item):
    image = client.call("observe", **key, id=item, editor=EDITOR,
                        request=dict(width=480, height=120, scale=2), delivery={"encoding": "none"})
    # The editor also exposes its drawn highlight, independent of the host's view reply.
    assert image["pointer"] and image["observation"] > 0
    assert [t["key"] for t in image["targets"] if t["value"]] == (
        [image["view"]["bed"]] if image["view"]["bed"] else [])
    return image


def experiment(a, b, item, space, report):
    from client import ToolError

    left = dict(space=space, observer="alice", viewId="garden")
    right = dict(space=space, observer="bob", viewId="garden")
    for client, key in ((a, left), (b, right)):
        client.call("view.create", **key, id=item)
        client.call("view", **key, id=item, editor=EDITOR)
    original = a.call("env.flush", space=space)
    assert not original["pending"] and not original["error"]
    rev = original["revision"]
    other = settings("west", "seed", grid=False)
    b.call("view", **right, id=item, editor=EDITOR, settings=other)
    b.call("view.update", **right, focus=dict(path="/beds", keys=["west"]))
    cases = report["cases"]
    failures = report["failures"]

    def verify(label, want, revision, path="/beds", selection=None):
        shared = a.call("view.attach", **left)
        actual = a.call("state", **left)["view"]["settings"]
        image = sample(a, left, item)
        assert not image["preview"] and image["view"] == actual
        separate = b.call("state", **right)["view"]["settings"]
        mirror = b.call("view.attach", **right)
        assert separate == other and sample(b, right, item)["view"] == other, separate
        status = a.call("env.status", space=space)
        assert status["revision"] == revision and not status["error"], status
        assert a.call("observe", **left, id=item)["value"] == {"west": 35, "east": 85}
        actual_pair = [shared["focus"]["path"], shared["focus"]["keys"]]
        other_pair = [mirror["focus"]["path"], mirror["focus"]["keys"]]
        cases[label] = dict(shared=actual_pair, settings=actual, other=other_pair, revision=revision,
                            generation=shared["generation"], order=[t["key"] for t in image["targets"]])
        if selection is None:
            selection = [want["bed"]] if want["bed"] else []
        assert other_pair == ["/beds", ["west"]]
        if actual != want or actual_pair != [path, selection]:
            failures.append(label)
        return shared

    west = settings("west", "seed")
    a.call("view", **left, id=item, editor=EDITOR, settings=west)
    v = verify("editor_to_inspector", west, rev)
    try:
        a.call("view", **left, id=item, editor=EDITOR, settings=settings("east", "seed"))
    except ToolError as exc:
        assert exc.payload["err"] == "RebindRequired", exc.payload
        report["keptChildOnParentSwitch"] = exc.payload["err"]
    else:
        raise AssertionError("Changing bed silently rebound plant=seed")
    b.call("view.attach", **left)
    b.call("view.update", **left, generation=v["generation"], focus=dict(path="/beds", keys=["east"]))
    verify("inspector_to_editor", settings("east"), rev)
    options = a.call("candidates", **left, id=item, editor=EDITOR, path="/plant")["items"]
    seed = next(x for x in options if x["value"] == "seed")
    report["plantCandidate"] = dict(label=seed["label"], keys=[x["value"] for x in options if x["value"]])
    if set(report["plantCandidate"]["keys"]) != {"seed", "east_2"}:
        failures.append("candidate_under_new_parent")
    # Explicitly finish choosing the east plant. A second observer still holds west/seed.
    a.call("view", **left, id=item, editor=EDITOR, settings=settings("east"))
    east = settings("east", "seed")
    a.call("view", **left, id=item, editor=EDITOR, settings=east)
    b.call("view.update", **left, focus=dict(path="/pots", keys=["west"]))
    verify("different_array_same_key", east, rev, "/pots", ["west"])
    b.call("view.update", **left, focus=dict(path="/beds", keys=["east"]))
    verify("same_parent", east, rev)
    reversed_values = dict(VALUES, beds=list(reversed(VALUES["beds"])))
    changed = b.call("write", space=space, id=item, revision=rev, values=reversed_values)["revision"]
    assert changed == rev + 1
    before = verify("reorder", east, changed)
    assert cases["reorder"]["order"] == ["east", "west"]

    def press_west(cancel):
        frame = sample(a, left, item)
        stroke = dict(left, observation=frame["observation"])
        targets = {t["key"]: (t["x"] + t["w"] / 2, t["y"] + t["h"] / 2)
                   for t in frame["targets"] if t["action"] == "select"}
        x, y = targets["west"]
        assert a.call("pointer", **stroke, phase="down", x=x, y=y)["preview"]
        x, y = targets["east"]
        a.call("pointer", **stroke, phase="drag", x=x, y=y)
        draft = sample(a, left, item)
        assert draft["preview"] and draft["view"] == settings("west")
        assert b.call("state", **right)["view"]["settings"] == other
        assert b.call("state", **left)["view"]["settings"] == east
        pending = b.call("view.attach", **left)
        assert pending["generation"] == before["generation"]
        assert pending["focus"]["keys"] == before["focus"]["keys"]
        if cancel:
            assert a.call("pointer", **stroke, phase="cancel")["cancelled"]
        else:
            assert a.call("pointer", **stroke, phase="up", x=x, y=y)["revision"] == changed

    press_west(True)
    assert verify("cancel", east, changed)["generation"] == before["generation"]
    press_west(False)
    after = verify("pointer_up", settings("west"), changed)
    if after["generation"] <= before["generation"]:
        failures.append("generation_after_click")
    b.call("view.update", **left, focus=dict(path="/beds", keys=[]))
    verify("clear", settings(""), changed)
    assert a.call("read", space=space, id=item)["value"] == reversed_values
    # View-only work adds no undo step. One undo must restore the original order.
    a.call("undo", space=space)
    restored = a.call("read", space=space, id=item)
    assert restored["value"] == VALUES
    verify("undo_reorder", settings(""), restored["revision"])
    # A group cannot fit in a single focus field. Removing one member must clear
    # the whole group, never silently leave the other member selected.
    b.call("view.update", **left, focus=dict(path="/beds", keys=["west", "east"]))
    verify("multiple", settings(""), restored["revision"], selection=["west", "east"])
    b.call("patch", space=space, id=item, revision=restored["revision"],
           patches=[dict(op="remove", path="/beds/@east")])
    removed = a.call("view.attach", **left)
    report["afterRemoval"] = dict(keys=removed["focus"]["keys"], settings=sample(a, left, item)["view"])
    if removed["focus"]["keys"] or report["afterRemoval"]["settings"] != settings(""):
        failures.append("remove_member_of_group")
    try:
        b.call("view.update", **left, focus=dict(path="/beds", keys=["east"]))
    except ToolError as exc:
        assert exc.payload["err"] == "PathNotFound", exc.payload
        report["missingSelection"] = exc.payload["err"]
    else:
        failures.append("accept_missing_key")
    assert b.call("state", **right)["view"]["settings"] == other
    a.call("undo", space=space)
    assert a.call("read", space=space, id=item)["value"] == VALUES
    saved = a.call("env.flush", space=space)
    assert saved["revision"] == saved["savedRevision"] and not saved["pending"] and not saved["error"]
    report["savedRevision"] = saved["savedRevision"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("release", type=Path, help="release with SDK, signed application and Plugins")
    args = parser.parse_args()
    release = args.release.resolve()
    sdk = release / "SDK"
    host = release / "Cutrans 0.49.app/Contents/MacOS/cutrans-headless"
    sys.path.insert(0, str(sdk))
    from client import Client, install_services

    source = HERE / NAME
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / ("garden-" + release.name + ".json")
    report = dict(release=release.name, hostSHA256=sha256(host.read_bytes()).hexdigest(),
                  sourceSHA256={p.name: sha256(p.read_bytes()).hexdigest() for p in source.glob("plugin.*")},
                  cases={}, failures=[])
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        home = Path(tmp) / "home"
        package = Path(tmp) / (NAME + ".cti")
        os.environ["TMPDIR"] = tmp
        for arg in ("--check", package):
            subprocess.run([sys.executable, "-B", sdk / "pack.py", source, arg], check=True)
        report["packageSHA256"] = sha256(package.read_bytes()).hexdigest()
        report["services"] = install_services(host, home, release / "Plugins", services="mcp")
        with runtime(host, home), Client(host, home=home, mode="attach") as a, \
                Client(host, home=home, mode="attach") as b:
            a.call("install", path=str(package))
            a.call("env.create", environment="garden")
            space = a.call("open", environment="garden")["space"]
            item = a.call("create", space=space, plugin=NAME, values=VALUES)["id"]
            experiment(a, b, item, space, report)
        with Client(host, home=home, mode="isolated") as c:
            space = c.call("open", environment="garden")["space"]
            assert c.call("read", space=space, id=item)["value"] == VALUES
            report["reopened"] = c.call("view", space=space, id=item, editor=EDITOR)["settings"]
            assert report["reopened"] == dict(bed="", plant="", pot="", grid=False)
            assert c.call("observe", space=space, id=item)["value"] == {"west": 35, "east": 85}
    proof.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(proof)
    assert not report["failures"], report["failures"]


if __name__ == "__main__":
    main()
