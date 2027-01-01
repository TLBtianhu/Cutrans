"""Read an environment folder the way a person or another program would."""
import hashlib
import json


def read(folder):
    """The saved state in the words of the `state` call."""
    table = json.loads((folder / "environment.json").read_bytes())
    comps = {}
    for number in table["compositions"]:
        c = json.loads((folder / f"Compositions/{number}.cut").read_bytes())
        comps[number] = dict(plugin=c["plugin"], id=int(number), title=c["title"], values=c["values"])
    return dict(format="cutrans/49", revision=table["revision"], next=int((folder / "next").read_bytes()), comps=comps,
                assets={n: dict(id=int(n), title=a["title"], size=a["size"], sha=a["sha256"]) for n, a in table["assets"].items()},
                folders=table["folders"], packages=table["plugins"])


def view_entry(document):
    """Compare the active entry in a saved VIEW with the single entry returned by view.read."""
    assert set(document) == {"kind", "uid", "environment", "active", "entries", "bindings"}
    assert document["kind"] == "view" and document["uid"] and document["environment"]
    assert isinstance(document["bindings"], list)
    assert all("environment" not in e for e in document["entries"].values())
    return dict(document["entries"][document["active"]], environment=document["environment"])


def files(folder):
    """Every file with its content. Equal answers mean equal folders."""
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()}


def stamp(folder):
    """Changes with every save, even one that writes the same text again."""
    return {p.relative_to(folder).as_posix(): (p.stat().st_ino, p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
            for p in sorted(folder.rglob("*")) if p.is_file()}


def packages(root):
    """Receipts of everything installed in a big folder, by name, newest first."""
    found = {}
    for path in (root / "Packages").glob("*/*/package.json"):
        note = json.loads(path.read_bytes())
        assert path.parent.name == f"{note['release']}-{note['digest'][:8]}" and path.parent.parent.name == note["name"]
        for f in note["files"]:
            data = (path.parent / f["path"]).read_bytes()
            assert len(data) == f["size"] and hashlib.sha256(data).hexdigest() == f["sha256"], (path, f["path"])
        assert {p.relative_to(path.parent).as_posix() for p in path.parent.rglob("*") if p.is_file()} == {"package.json", *(f["path"] for f in note["files"])}
        found.setdefault(note["name"], []).append(note)
    for notes in found.values():
        notes.sort(key=lambda n: -n["release"])
    return found
