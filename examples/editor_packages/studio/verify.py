"""Exercise the two independent CTIs with a frozen SDK and signed executables."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
CORE = "studio.folio"
DESK = "studio.bindery"
EDITOR = DESK + "/fold"
AUTHOR = dict(observer="binder", viewId="proof")
SOURCE = "印前"
DEST = "展览"
TITLE = "风雪图册"
BOOKS = [
    {"$id": "spring", "name": "风", "pages": 9},
    {"$id": "autumn", "name": "风", "pages": 14},
    {"$id": "winter", "name": "雪", "pages": 7},
]
PAPER = dict(sheets=9, blanks=6)


def digest(file):
    return hashlib.sha256(file.read_bytes()).hexdigest()


def save_json(file, value):
    file.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def pack(sdk, root, name, *args):
    cti = root / (name + ".cti")
    subprocess.run([sys.executable, "-B", sdk / "pack.py", HERE / name, cti, *args],
                   check=True, cwd=root, timeout=120)
    return cti


def projection(c, space, number, expected=PAPER):
    result = c.call("observe", space=space, id=number)
    assert result["request"] == {} and result["value"] == expected, result
    return result["value"]


def snapshot(c, home, space, environment, number):
    status = c.call("env.flush", space=space)
    assert status["revision"] == status["savedRevision"] and not status["error"]
    path = home / "Environments" / environment
    assert set(json.loads((path / "environment.json").read_bytes())["plugins"]) == {CORE}
    return dict(revision=status["revision"], id=status["id"], projection=projection(c, space, number),
                hashes={str(f.relative_to(path)): digest(f)
                        for f in (path / "environment.json", *sorted((path / "Compositions").glob("*.cut")))})


def frame(c, key, number, *, png=False):
    return c.call("observe", **key, id=number, editor=EDITOR, request=dict(width=600, height=300),
                  delivery={} if png else dict(encoding="none"))


def gestures(c):
    # Keep deliberate edits in a scratch space so every disk composition stays byte-identical.
    space = c.call("blank")["space"]
    number = c.call("create", space=space, plugin=CORE, values=dict(books=BOOKS))["id"]
    key = dict(space=space, **AUTHOR)
    other = dict(space=space, observer="printer", viewId="proof")
    for view in (key, other):
        c.call("view.create", **view, id=number)
        c.call("view", **view, id=number, editor=EDITOR)
    original = c.call("view.read", **other)["document"]
    for phase in ("cancel", "up"):
        shot = frame(c, key, number)
        handle, = [r for r in shot["targets"] if r["key"] == "autumn"]
        stroke = dict(key, observation=shot["observation"])
        x, y = handle["x"] + handle["w"] / 2, handle["y"] + handle["h"] / 2
        step = shot["width"] / shot["view"]["window"]["span"]
        c.call("pointer", **stroke, phase="down", x=x, y=y)
        draft = c.call("pointer", **stroke, phase="drag", x=x+step*3, y=y)
        assert draft["preview"] and "values" not in draft
        changed = dict(sheets=10, blanks=7)
        assert c.call("observe", **key, id=number, preview=True)["value"] == changed
        assert c.call("observe", **other, id=number)["value"] == PAPER
        if phase == "cancel":
            c.call("pointer", **stroke, phase="cancel")
            assert c.call("view.read", **key)["document"] == original
        else:
            result = c.call("pointer", **stroke, phase="up", x=x+step*3, y=y)
            assert result["revision"] == shot["revision"] + 1
            assert c.call("read", space=space, id=number, path="/books/@autumn/pages")["value"] == 17
            assert c.call("read", space=space, id=number, path="/books/@spring/pages")["value"] == 9
            assert frame(c, key, number)["view"]["book"] == "autumn"
            projection(c, space, number, changed)
            c.call("undo", space=space)
        assert c.call("view.read", **other)["document"] == original
        projection(c, space, number)
    return dict(initial=PAPER, cancelled=PAPER, committed=changed, undo=PAPER)


def desktop(program, home, root, proof, number, revision, dark):
    file = root / "targets.json"
    png = root / "desktop.png"
    size = "840x600" if dark else "1280x760"
    script = f"resize:{size};id:resume/{DEST};targets:{file}"
    args = [program, "--silent", f"--nanoui-snapshot={png}", f"--nanoui-script={script}"]
    if dark:
        args.append("--nanoui-dark")
    result = subprocess.run(args, env=dict(os.environ, CUTRANS_HOME=str(home)), cwd=root,
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["id"] == number and report["revision"] == revision and not report["layoutIssue"], report
    assert all(report[k] == v for k, v in AUTHOR.items())
    assert report["selection"] == ["autumn"] and report["selectionPath"] == "/books"
    ui = {t["id"]: t for t in json.loads(file.read_bytes())}
    assert ui["image/stage"]["label"] == EDITOR and ui["image/stage"]["available"]
    assert not any(k.startswith("transport/") for k in ui)
    assert ui["row/books/@autumn"]["selected"] and not ui["row/books/@spring"]["selected"]
    if not dark:
        assert ui["view/field/window/span"]["value"] == "16 页"
        assert ui["view/field/window/skip"]["value"] == "2 页"
    name = f"studio-{size}.png"
    (proof / name).write_bytes(png.read_bytes())
    return dict(screenshot=name, sha256=digest(png), editor=EDITOR, dark=dark,
                **{k: report[k] for k in ("observer", "viewId", "id", "selection", "revision")})


def pick_first_book(program, home, root, revision):
    # Reopen the same narrow desktop and use its actual surface geometry.
    ui = json.loads((root / "targets.json").read_bytes())
    image, = [t for t in ui if t["id"] == "image/stage"]
    p, scale = image["pixels"], image["deviceScale"]
    x, y = round((p["x"] + p["w"]/4) / scale), round((p["y"] + p["h"]/6) / scale)

    def contains(rect):
        return (rect["x"] <= x*scale < rect["x"] + rect["w"]
                and rect["y"] <= y*scale < rect["y"] + rect["h"])

    assert contains(image["visiblePixels"]) and not any(map(contains, image["occludedPixels"]))
    script = f"resize:840x600;id:resume/{DEST};at:{x},{y}"
    result = subprocess.run([program, "--silent", "--nanoui-dark", f"--nanoui-script={script}",
                             f"--nanoui-snapshot={root/'picked.png'}"],
                            env=dict(os.environ, CUTRANS_HOME=str(home)), cwd=root,
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    gui = json.loads(result.stdout)
    assert gui["selection"] == ["spring"] and gui["revision"] == revision, gui
    return dict(x=x, y=y, selection=gui["selection"], revision=gui["revision"])


def run(release, root, proof):
    sdk = release / "SDK"
    macos = release / "Cutrans 0.49.app" / "Contents" / "MacOS"
    host, gui = macos / "cutrans-headless", macos / "cutrans"
    sys.path.insert(0, str(sdk))
    from client import Client, ToolError, install_services

    home = root / "U"
    os.environ["TMPDIR"] = str(root)
    os.environ["CUTRANS_HOME"] = str(home)
    report = dict(sha256={p.name: digest(p) for p in (host, gui, sdk / "client.py")}, pids=[])
    report["services"] = install_services(host, home, release / "Plugins", services="mcp")
    core = pack(sdk, root, CORE)
    with Client(host, home=home, mode="isolated") as c:
        report["pids"].append(c.process.pid)
        c.call("install", path=str(core))
        c.call("env.create", environment=SOURCE)
        a = c.call("open", environment=SOURCE)["space"]
        i = c.call("create", space=a, plugin=CORE, title=TITLE, values=dict(books=BOOKS))["id"]
        assert not c.call("editors", space=a, id=i)["editors"]
        assert DESK not in {p["name"] for p in c.call("library")["packages"]}
        first = snapshot(c, home, a, SOURCE, i)
        report["coreOnly"] = first

    desk = pack(sdk, root, DESK, "--lib", HERE / CORE)
    report["sha256"].update({p.name: digest(p) for p in (core, desk)})
    report["services"] += install_services(host, home, release / "Plugins", services=["gui", "encode.png"])
    with Client(host, home=home, mode="isolated") as c:
        report["pids"].append(c.process.pid)
        c.call("install", path=str(desk))
        report["gestures"] = gestures(c)
        a = c.call("open", environment=SOURCE)["space"]
        source = dict(space=a, **AUTHOR)
        window = dict(skip=1, span=20)
        c.call("view.create", **source, id=i, position=dict(page=5),
               states=dict(paper=dict(type=DESK + "/pages", value=window)))
        c.call("view", **source, id=i, editor=EDITOR, settings=dict(book="spring", blanks=False))
        settings = dict(window=window, book="spring", blanks=False)
        assert frame(c, source, i)["view"] == settings
        c.call("view.save", **source, name="proof")
        c.call("view.save", **source, name="paper", template=True)
        c.call("view.flush")
        original = c.call("view.saved", name="proof")["document"]
        assert original["kind"] == "view" and original["uid"]
        doc = original["entries"][original["active"]]
        template = c.call("view.saved", name="paper")["document"]
        assert set(template) == {"kind", "uid", "settings"} and template["kind"] == "template"
        assert template["uid"] != original["uid"]
        assert template["settings"] == {k: doc[k] for k in ("editor", "editors", "states")}
        assert template["settings"]["editors"] == {EDITOR: {"blanks": False}}
        report["template"] = template
        c.call("env.create", environment=DEST)
        b = c.call("open", environment=DEST)["space"]
        # The same title and old number belong to another book in the destination.
        other = c.call("create", space=b, plugin=CORE, title=TITLE,
                       values=dict(books=[dict(name="风", pages=2)]))["id"]
        copied = c.call("env.copy", space=b, roots=[i], **{"from": a})
        j = copied["ids"][0]
        assert i == other and i != j
        second = snapshot(c, home, b, DEST, j)
        sample = dict(space=b, observer="guest", viewId="sample")
        c.call("view.open", **sample, name="paper", id=other)
        assert frame(c, sample, other)["view"] == dict(settings, book="")
        new = c.call("view.read", **sample)["document"]
        assert not new["focus"]["keys"] and not new["position"] and new["target"] == other
        key = dict(space=b, **AUTHOR)
        try:
            c.call("view.open", **key, name="proof")
        except ToolError as exc:
            assert exc.payload["err"] == "WrongEnvironment", exc
            report["withoutMapping"] = exc.payload["err"]
        else:
            raise AssertionError("跨环境未传 mapping 却接受了旧合成号")
        opened = c.call("view.open", **key, name="proof", mapping=copied["map"])
        assert not opened["warnings"] and opened["id"] == j
        assert frame(c, key, j)["view"] == settings
        assert c.call("view.read", **key)["document"] == dict(doc, target=j, environment=second["id"])
        c.call("view.save", **key, name="gallery")
        c.call("view.remember", space=b, items=[AUTHOR])
        c.call("view.flush")
        assert snapshot(c, home, a, SOURCE, i) == first
        assert snapshot(c, home, b, DEST, j) == second
        report.update(mapping=copied["map"], copied=second)
        before = frame(c, key, j, png=True)
        report["beforeImage"] = hashlib.sha256(base64.b64decode(before["image"])).hexdigest()

    # Edit the UTF-8 view on disk only after the entire owning process has exited.
    view_file = home / "Views" / "gallery.view"
    gallery = json.loads(view_file.read_bytes())
    assert gallery["environment"] == second["id"] and gallery["uid"] != original["uid"]
    active = gallery["entries"][gallery["active"]]
    active["position"]["page"] = 8
    active["focus"]["keys"] = ["autumn"]
    active["states"]["paper"]["value"] = dict(skip=2, span=16)
    active["editors"][EDITOR]["blanks"] = True
    save_json(view_file, gallery)
    edited = dict(active, environment=gallery["environment"])
    report["edited"] = edited
    expected = dict(book="autumn", window=dict(skip=2, span=16), blanks=True)
    report["desktop"] = [desktop(gui, home, root, proof, j, second["revision"], dark) for dark in (False, True)]
    assert json.loads(view_file.read_bytes()) == gallery

    with Client(host, home=home, mode="isolated") as c:
        report["pids"].append(c.process.pid)
        b = c.call("open", environment=DEST)["space"]
        key = dict(space=b, **AUTHOR)
        assert not c.call("view.resume", space=b)["warnings"]
        assert c.call("view.read", **key)["document"] == edited
        shot = frame(c, key, j, png=True)
        assert shot["view"] == expected and shot["request"]["position"] == edited["position"]
        image = hashlib.sha256(base64.b64decode(shot["image"])).hexdigest()
        assert image != report["beforeImage"]
        report["editedImage"] = image
        protected = digest(view_file)
        c.call("uninstall", plugin=DESK)
        assert not c.call("editors", space=b, id=j)["editors"]
        now = c.call("view.read", **key)
        assert now["name"] == "gallery" and now["document"] == edited
        report["hotUnloadStates"] = c.call("view.attach", **key)["states"]
        assert not report["hotUnloadStates"]
        c.call("view.flush")
        assert digest(view_file) == protected
        assert snapshot(c, home, b, DEST, j) == second

    with Client(host, home=home, mode="isolated") as c:
        report["pids"].append(c.process.pid)
        b = c.call("open", environment=DEST)["space"]
        key = dict(space=b, **AUTHOR)
        degraded = c.call("view.resume", space=b)
        warnings = degraded["warnings"]
        for name in (EDITOR, DESK + "/pages"):
            assert any(w["subject"] == name and w["code"] == "MissingPackage" and w["preserved"]
                       and w["path"] for w in warnings), warnings
        assert degraded["views"][0]["name"] == "gallery"
        assert c.call("view.read", **key)["document"] == edited
        assert c.call("view.attach", **key)["states"] == report["hotUnloadStates"]
        assert not c.call("editors", space=b, id=j)["editors"]
        copy = dict(key, viewId="backup")
        c.call("view.open", **copy, name="gallery")
        c.call("view.update", **copy, position=dict(page=11))
        assert c.call("view.read", **copy)["document"] == dict(edited, position=dict(page=11))
        c.call("view.flush")
        assert digest(view_file) == protected
        report["warnings"] = warnings
        assert snapshot(c, home, b, DEST, j) == second
        c.call("install", path=str(desk))

    with Client(host, home=home, mode="isolated") as c:
        report["pids"].append(c.process.pid)
        b = c.call("open", environment=DEST)["space"]
        key = dict(space=b, **AUTHOR)
        restored = c.call("view.resume", space=b)
        assert not restored["warnings"] and restored["views"][0]["name"] == "gallery"
        assert c.call("view.read", **key)["document"] == edited
        shot = frame(c, key, j, png=True)
        assert shot["view"] == expected
        assert hashlib.sha256(base64.b64decode(shot["image"])).hexdigest() == image
        report["restoredImage"] = image
        a = c.call("open", environment=SOURCE)["space"]
        report["finalSource"] = snapshot(c, home, a, SOURCE, i)
        report["finalDestination"] = snapshot(c, home, b, DEST, j)
        assert report["finalSource"] == first and report["finalDestination"] == second
        assert c.call("view.saved", name="proof")["document"] == original
        assert c.call("view.saved", name="paper")["document"] == template
    assert digest(view_file) == protected
    report["protectedViewSha256"] = protected
    report["clicked"] = pick_first_book(gui, home, root, second["revision"])
    with Client(host, home=home, mode="isolated") as c:
        report["pids"].append(c.process.pid)
        b = c.call("open", environment=DEST)["space"]
        key = dict(space=b, **AUTHOR)
        assert not c.call("view.resume", space=b)["warnings"]
        picked = frame(c, key, j, png=True)
        assert picked["view"] == dict(expected, book="spring")
        assert picked["request"]["position"] == edited["position"]
        report["afterClick"] = picked["view"]
        assert snapshot(c, home, b, DEST, j) == second
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--release", required=True, type=Path)
    args = parser.parse_args()
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        result = run(args.release.resolve(), Path(tmp), proof)
    save_json(proof / "studio.json", result)
    print("分册用纸与装订台复验通过", proof / "studio.json")
