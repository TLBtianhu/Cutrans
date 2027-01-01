"""Exercise local choices through the real host and an independent editor."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services

ROOT = Path(__file__).resolve().parents[3]
SDK = ROOT / "sdk"
sys.path.insert(0, str(SDK))
from client import Client, ToolError
import disk


def obj(**fields):
    return dict(type="object", fields=fields)


def rows(**fields):
    return dict(type="array", items=obj(name=dict(type="string"), **fields),
                identity=True, label="name")


def choices(required=False):
    def select(path):
        return dict(type="local", target=path, required=required)
    return obj(track=select("/tracks"), clip=select("/tracks/{track}/clips"),
               note=select("/tracks/{track}/clips/{clip}/notes"))


def fixtures(tmp):
    # Both packages display the same title. The editor has its own schema,
    # and only the composition owns tracks. A homonym in the form root is
    # deliberately different from the actual parent in "pick".
    timeline = dict(abi=49, name="test.timeline", title="Studio",
                    formats={"test.score": dict(present="value")}, projection="test.score",
                    schema=obj(tracks=rows(clips=rows(notes=rows())), pick=choices(),
                               track=dict(type="string"), result=dict(type="string")),
                    actions={"inspect": dict(title="Inspect", args=obj(
                        pick=choices(True), track=dict(type="string")))},
                    ui=dict(kind="column", children=[
                        dict(kind="field", path="/pick/track", control="menu"),
                        dict(kind="field", path="/pick/clip"),
                        dict(kind="field", path="/pick/note"),
                        dict(kind="action", name="inspect")]))
    editor = dict(abi=49, name="test.inset", title="Studio", requires=["test.timeline"],
                  editors={"canvas": {"target": "test.timeline", "title": "Studio", "as": "image",
                                      "pointer": True, "schema": obj(
                                          zoom=dict(type="integer", default=1), pick=choices(),
                                          track=dict(type="string"))}})
    for manifest, source in ((timeline, TIMELINE), (editor, EDITOR)):
        path = tmp / manifest["name"]
        path.mkdir()
        (path / "plugin.json").write_text(json.dumps(manifest))
        (path / "plugin.c").write_text(source)
        package = tmp / (path.name + ".cti")
        libs = ["--lib", tmp / "test.timeline"] if manifest is editor else []
        subprocess.run([sys.executable, "-B", SDK / "pack.py", path, package, *libs],
                       cwd=tmp, check=True, stdout=subprocess.DEVNULL)
        yield package


TIMELINE = r'''
#include "Cutrans.h"

CTV ct_render(CT *c, CTV values) { return values; }

CTV ct_action(CT *c, const char *name, CTV values, CTV args) {
    CTV pick=c->get(args,"pick");
    CTV parent=values;
    const char *lists[]={"tracks","clips","notes"};
    const char *names[]={"track","clip","note"};
    for (int i=0;i<3;++i) {
        CTV list=c->get(parent,lists[i]);
        parent=c->byKey(list,c->text(c->get(pick,names[i])));
        if (!parent) return c->fail(c,"lost target");
    }
    CTV out=c->clone(c,values);
    c->put(c,out,"result",c->get(parent,"name"));
    return out;
}
'''

EDITOR = r'''
#include "Cutrans.h"

CTV ct_draw(CT *c, CTV values, CTV view) {
    void *pixels;
    size_t w=c->number(c->get(c->request,"width")), h=c->number(c->get(c->request,"height"));
    CTV image=c->buffer(c,4*w*h,&pixels);
    if (image) memset(pixels,0,4*w*h);
    return image;
}

CTV ct_interact(CT *c, CTV values, CTV view, CTV event, CTV gesture) {
    CTV out=c->object(c), next=c->clone(c,view), pick=c->clone(c,c->get(view,"pick"));
    c->put(c,pick,"track",c->str(c,"b"));
    if (c->number(c->get(event,"x")) > 10) {
        c->put(c,pick,"clip",c->str(c,""));
        c->put(c,pick,"note",c->str(c,""));
    }
    c->put(c,next,"pick",pick);
    c->put(c,out,"view",next);
    return out;
}
'''


def choice(track, clip="same", note="n"):
    return dict(track=track, clip=clip, note=note)


def track(key):
    return {"$id": key, "name": "Track", "clips": [
        {"$id": "same", "name": "Clip", "notes": [
            {"$id": "n", "name": key + ".n"},
            {"$id": "other", "name": key + ".other"}]},
        {"$id": key, "name": "Clip", "notes": [{"$id": "n", "name": key + ".own"}]}]}


def check(exe, runtime, tmp):
    home = tmp / "profile"
    prepare_services(exe, home, runtime=runtime)
    client = Client(exe, home=home, mode="isolated")
    client.env.update(CUTRANS_RUNTIME=str(runtime), HOME=str(tmp), TMPDIR=str(tmp) + "/")
    saved = home / "Environments/local"
    editor = "test.inset/canvas"
    rejected = []

    def state():
        return c.call("state", space=space)

    def call(op, **kw):
        return c.call(op, space=space, id=target, **kw)

    def view(observer, pick=None):
        kw = {} if pick is None else dict(settings=dict(zoom=3, pick=pick, track="decoy"))
        return call("view", observer=observer, viewId="one", editor=editor, **kw)["settings"]

    def patch(**values):
        return [dict(op="replace", path="/pick/" + k, value=v) for k, v in values.items()]

    def fail(op, reason, **kw):
        c.call("env.flush", space=space)
        before = disk.files(saved)
        try:
            call(op, **kw)
        except ToolError as exc:
            assert reason in exc.payload["message"], (reason, exc.payload)
            rejected.append(reason)
        else:
            raise AssertionError((op, reason))
        c.call("env.flush", space=space)
        assert disk.files(saved) == before

    with client as c:
        for archive in fixtures(tmp):
            c.call("install", path=str(archive))
        c.call("env.create", environment="local")
        space = c.call("open", environment="local")["space"]
        values = dict(tracks=[track("a"), track("b")], pick=choice("a"), track="decoy")
        target = c.call("create", space=space, plugin="test.timeline", values=values)["id"]
        other = c.call("create", space=space, plugin="test.timeline",
                       values=dict(tracks=[track("b")]))["id"]
        original = call("observe")["value"]
        start = state()["revision"]
        c.call("env.flush", space=space)
        before = disk.files(saved)
        alice = view("alice", choice("a"))
        bob = view("bob", choice("b"))
        assert view("alice") == alice and view("bob") == bob
        assert c.call("view", space=space, observer="alice", viewId="two", id=target,
                      editor=editor)["settings"]["pick"] == choice("", "", "")
        assert c.call("view", space=space, observer="alice", viewId="one", id=other,
                      editor=editor)["settings"]["pick"] == choice("", "", "")
        assert view("alice") == alice
        ctx = dict(observer="alice", viewId="one", editor=editor)
        fail("view", "RebindRequired", **ctx, settings=dict(alice, pick=choice("b")))
        fail("view", "DanglingLocal", **ctx, settings=dict(alice, pick=choice("a", "b")))
        assert view("alice") == alice
        for x in (5, 15, 20):
            frame = call("observe", **ctx, request=dict(width=32, height=16))
            token = frame["observation"]
            args = dict(ctx, observation=token, x=x, y=4)
            if x == 5:
                fail("pointer", "RebindRequired", **args, phase="down")
                continue
            call("pointer", **args, phase="down")
            assert call("observe", **ctx, request=dict(width=32, height=16))["view"]["pick"] == choice("b", "", "")
            call("pointer", **args, phase="cancel" if x == 15 else "up")
            assert view("alice")["pick"] == (choice("a") if x == 15 else choice("b", "", ""))
        assert view("alice", choice("b"))["pick"] == choice("b")
        assert view("alice", choice("a", "", ""))["pick"] == choice("a", "", "")
        assert view("alice", choice("a")) == alice
        assert view("bob") == bob and call("observe")["value"] == original
        assert state()["revision"] == start and disk.files(saved) == before
        assert "test.inset" not in state()["packages"]

        fail("patch", "RebindRequired", patches=patch(track="b"))
        fail("patch", "/pick/note", patches=patch(track="b", clip="same"))
        fail("write", "RebindRequired", values=dict(values, pick=choice("b")))
        fail("action", "DanglingLocal", name="inspect", args=dict(pick=choice("b", "a")))
        fail("action", "RequiredSelection", name="inspect", args=dict(pick=choice("b", "", "")))
        fail("patch", "DanglingLocal", patches=[dict(op="remove", path="/tracks/@a")])
        call("patch", patches=patch(**choice("b")))
        assert state()["revision"] == start + 1
        fail("patch", "Conflict", revision=start, patches=patch(note="other"))
        call("undo")
        assert call("read", path="/pick")["value"] == choice("a")
        call("redo")
        assert call("read", path="/pick")["value"] == choice("b")
        tracks = call("read", path="/tracks")["value"]
        tracks.reverse()
        tracks[1]["clips"].reverse()
        tracks[1]["name"] = "renamed"
        call("patch", patches=[dict(op="replace", path="/tracks", value=tracks)])
        assert view("alice") == alice and view("bob") == bob
        for name in ("b", "a"):
            call("action", name="inspect", args=dict(pick=choice(name), track="decoy"))
            assert call("observe")["value"]["result"] == name + ".n"
        call("patch", patches=[dict(op="remove", path="/tracks/@a/clips/@same")])
        assert view("alice") == dict(alice, pick=choice("a", "", ""))
        assert view("bob") == bob
        call("patch", patches=[dict(op="remove", path="/tracks/@a")])
        c.call("env.flush", space=space)
        after = disk.files(saved)
        assert view("alice") == dict(alice, pick=choice("", "", ""))
        assert view("bob") == bob and disk.files(saved) == after
        final = state()["revision"]
        c.call("close", space=space)
        space = c.call("open", environment="local")["space"]
        assert view("bob")["pick"] == choice("", "", "")
        assert call("read", path="/pick")["value"] == choice("b")
        assert state()["revision"] == final
    return dict(rejected=rejected, observers=2, initial=start, final=final, viewRevisions=0)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as scratch:
        result = check(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), Path(scratch))
        report = json.dumps(result, ensure_ascii=False, indent=2)
        (Path(os.environ["CUTRANS_PROOF_DIR"]) / "local32.json").write_text(report + "\n")
        print(report)
