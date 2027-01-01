"""Exercise the complete navigation stack through a real MCP connection."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services
import disk

ROOT = Path(__file__).resolve().parents[3]
SDK = ROOT / "sdk"
sys.path.insert(0, str(SDK))
from client import Client, ToolError


def package(tmp):
    src = tmp / "trail"
    src.mkdir()
    ref = dict(type="ref", format="test.position")
    note = dict(type="object", fields={"pitch":dict(type="number")})
    point = dict(type="object", fields={"source":dict(ref, locate="custom"),
                                        "notes":dict(type="array", identity=True, items=note)})
    table = dict(type="array", identity=True, items=point)
    published = {"main":dict(path="/rows"), "alias":dict(path="/rows"), "extra":dict(path="/other")}
    collections = {k:dict(title=k) for k in published}
    view = dict(type="object", fields={"pick":dict(type="local", target="/rows"), "zoom":dict(type="number")})
    editor = {"target":"test.trail", "title":"Scopes", "pointer":True, "as":"image", "schema":view}
    focus_view = dict(view, fields=dict(view["fields"], note=dict(type="local", target="/rows/{pick}/notes")))
    doc = dict(abi=46, name="test.trail", title="trail",
               formats={"test.position":{"present":"value","collections":collections}},
               projection="test.position", publish=published,
               schema=dict(type="object", fields={"rows":table, "other":table, "hidden":table,
                            "level":dict(type="number"), "passthrough":dict(ref, locate="identity"),
                            "still":dict(ref, locate="origin"),"unknown":ref}),
               editors={"first":dict(editor, primary=True, focus="pick", schema=focus_view), "second":editor})
    (src / "plugin.json").write_text(json.dumps(doc))
    (src / "plugin.c").write_text(r'''
#include "media/Location.h"
CTV ct_render(CT *c, CTV v) { return c->fail(c,"navigation must never render"); }
CTV ct_draw(CT *c, CTV v, CTV view) {
    const size_t n=c->number(c->get(c->request,"width"))*c->number(c->get(c->request,"height"));
    void *rgba;
    return c->buffer(c,n*4,&rgba);
}
CTV ct_interact(CT *c, CTV v, CTV view, CTV event, CTV gesture) {
    CTV out=c->object(c), next=c->clone(c,v);
    c->put(c,next,"level",c->num(c,99));
    c->put(c,out,"values",next);
    return out;
}
CTV ct_locate(CT *c, CTV v) {
    CTV q=c->request, out=c->array(c);
    CTV position=c->get(q,"position");
    double t=c->number(c->get(position,"t"));
    int back=c->number(c->get(q,"reverse"));
    const char *path=c->text(c->get(q,"path"));
    if (strstr(path,"@offline/")) return c->fail(c,"map unavailable");
    if (strstr(path,"@member/")) {
        CTV item=ct_location_hit(c,position);
        c->put(c,item,"member",c->get(q,"member"));
        c->append(c,out,item);
        return out;
    }
    if (strstr(path,"@none/")) return out;
    if (strstr(path,"@aisle/")) {
        // A location convention unrelated to time, pixels or public members.
        if (c->get(position,"t") || !c->get(position,"row")) return c->fail(c,"wrong domain");
        CTV next=c->clone(c,position);
        c->put(c,next,"row",c->num(c,c->number(c->get(position,"row"))+(back?-10:10)));
        c->append(c,out,ct_location_hit(c,next));
        return out;
    }
    if (strstr(path,"@freeze/")) {
        if (back && t!=1) return out;
        c->append(c,out,back?ct_media_interval(c,2,6):ct_media_time(c,1));
        return out;
    }
    if (strstr(path,"@rate/")) {
        const char *signal=c->text(c->get(position,"signal"));
        if (!signal || strcmp(signal,"audio")) return out;
        if (back) {
            const char *m=c->text(ct_location_key(c,q,"main"));
            if (!m || strcmp(m,"lead")) return out;
        }
        CTV item=ct_media_time(c,t+(back?-1:1)*c->number(c->get(position,"rate"))/100.);
        if (!back) c->put(c,item,"member",ct_location_member(c,"main",c->str(c,"lead")));
        c->append(c,out,item);
        return out;
    }
    for (int i=0;i<2;i++) {
        const char *key=i?"far":"near";
        if ((!i&&strstr(path,"@far/")) || (i&&strstr(path,"@near/"))) continue;
        const char *branch=c->text(c->get(q,"branch"));
        if (branch && strcmp(key,branch)) continue;
        CTV item=ct_media_time(c,t+(back?1:-1)*(i?7:2));
        c->put(c,item,"branch",c->str(c,key));
        c->put(c,item,"label",c->str(c,"Same title"));
        c->append(c,out,item);
    }
    return out;
}
''')
    result = tmp / "test.trail.cti"
    subprocess.run([sys.executable, "-B", SDK / "pack.py", src, result],
                   cwd=tmp, check=True, stdout=subprocess.DEVNULL)
    return result


def check(exe, runtime, tmp):
    archive = package(tmp)
    home = tmp / "home"
    prepare_services(exe, home, runtime=runtime)
    client = Client(exe, home=home, mode="isolated")
    client.env.update(CUTRANS_RUNTIME=str(runtime), HOME=str(tmp), TMPDIR=str(tmp)+"/")
    rejected = []
    with client as c:
        c.call("install", path=str(archive))
        c.call("env.create", environment="trail")
        space = c.call("open", environment="trail")["space"]
        env = home / "Environments" / "trail"

        def call(tool, slot="a", **kw):
            return c.call(tool, space=space, observer="one", viewId=slot, **kw)

        def fail(code, op, **kw):
            state = call("nav.state")
            try:
                call(op, **kw)
            except ToolError as err:
                assert code in str(err), err
                rejected.append(code)
            else:
                raise AssertionError((code, op, kw))
            assert call("nav.state") == state

        def create(**values):
            return c.call("create", space=space, plugin="test.trail", values=values)["id"]

        def row(key, source):
            return {"$id":key, "source":source}

        def path(key):
            return "/rows/@" + key + "/source"

        def edit(rows):
            return c.call("patch", space=space, id=parent, patches=[dict(op="replace",path="/rows",value=rows)])

        def enter(key, t, slot="a", **extras):
            position = {k: extras.pop(k) for k in ("rate", "signal") if k in extras}
            return call("nav.enter", slot, id=parent, path=path(key),
                        request=dict(position=dict(t=t, **position), **extras))

        def frame(slot):
            return call("observe", slot, editor="test.trail/second", id=parent,
                        request=dict(width=6, height=4))["observation"]

        leaf = create(rows=[{"$id":"lead"}])
        shared = [{"$id":"same", "pitch":42}]
        child = create(rows=[row("rate",leaf),dict(row("near",leaf),notes=shared),dict(row("lead",leaf),notes=shared),row("aisle",leaf)],
                       other=[row("near",leaf),row("outside",leaf)], hidden=[row("private",leaf)], passthrough=leaf)
        rows = [row(key, child) for key in ("near","far","freeze","none","rate","fork","offline","member","aisle")]
        parent = create(rows=rows, other=[row("near",leaf),row("outside",leaf),row("lead",leaf),row("private",leaf)],
                        still=leaf, unknown=leaf)
        initial = c.call("env.flush", space=space)["revision"]
        stamp = disk.stamp(env)
        call("view", id=parent, editor="test.trail/second", settings=dict(pick="near",zoom=2))
        q = frame("a")
        other = frame("b")
        call("pointer", observation=q, phase="down", x=3,y=1)
        fail("UnstablePath","nav.enter",id=parent,path="/rows/0/source")
        fail("InvalidDirection","nav.enter",id=parent,path=path("near"),request=dict(reverse=True))
        assert enter("fork",12)["ambiguous"] and frame("a") == q
        assert enter("near",12)["position"]["t"] == 10
        assert call("state")["view"]["id"] == child
        fail("InvalidObservation", "pointer", observation=q, phase="up", x=3,y=1)
        call("pointer", "b", observation=other, phase="down", x=4,y=2)
        call("pointer", "b", observation=other, phase="cancel")
        assert enter("far",12,"b")["position"]["t"] == 5
        assert c.call("nav.state",space=space, observer="two",viewId="a")["depth"] == 0
        fail("NavigationMismatch", "nav.enter", id=parent, path=path("near"))
        leaf_hit = call("nav.enter", id=child,path=path("near"))
        assert (leaf_hit["id"],leaf_hit["position"]["t"],leaf_hit["depth"]) == (leaf,8,2)
        h = call("nav.state")["history"]
        assert [s["id"] for s in h] == [parent,child]
        assert [s["path"] for s in h] == [path("near")]*2
        assert call("nav.back", request=dict(position=dict(t=9), sync=True))["position"]["t"] == 11
        assert call("nav.back", request=dict(sync=True))["position"]["t"] == 13
        assert call("state")["view"] == dict(id=parent,editor="test.trail/second",settings=dict(pick="near",zoom=2))
        assert call("nav.back","b")["position"]["t"] == 12
        fail("NoNavigation","nav.back")
        for named in ("still","unknown"):
            assert not call("nav.enter",id=parent,path="/"+named,request=dict(position=dict(t=5)))["mapped"]
            fail("NoLocation","nav.back",request=dict(sync=True,position=dict(t=1)))
            assert call("nav.back")["position"]["t"] == 5
        aisle = path("aisle")
        point = dict(row=4, station={"zone": "north", "slots": [1, 2]})
        for owner, offset in ((parent, 10), (child, 20)):
            request = dict(position=point) if owner == parent else {}
            result = call("nav.enter", id=owner, path=aisle, request=request)
            assert result["position"] == dict(point, row=4 + offset)
        history = call("nav.state")["history"]
        assert [step["request"]["position"]["row"] for step in history] == [4, 14]
        assert [step["hit"]["position"]["row"] for step in history] == [14, 24]
        assert call("nav.back", request=dict(sync=True, position=dict(point, row=27)))["position"] == dict(point, row=17)
        assert call("nav.back", request=dict(sync=True))["position"] == dict(point, row=7)
        # An ambiguous visit must leave both the cursor and history untouched.
        choice = enter("fork",12)
        assert choice["ambiguous"] and [v["position"]["t"] for v in choice["positions"]] == [10,5]
        assert [v["label"] for v in choice["positions"]] == ["Same title"]*2
        assert [v["branch"] for v in choice["positions"]] == ["near","far"]
        assert call("nav.state")["depth"] == 0
        fail("InvalidChoice","nav.enter", id=parent,path=path("fork"),request=dict(position=dict(t=12),choice=2))
        assert enter("fork",12,choice=1)["branch"] == "far"
        assert call("nav.back",request=dict(sync=True,position=dict(t=7)))["position"]["t"] == 14
        assert enter("freeze",3)["position"]["t"] == 1
        fail("NoLocation", "nav.back", request=dict(sync=True, position=dict(t=3)))
        assert call("nav.back",request=dict(sync=True,position=dict(t=1)))["position"]["t"] == 3
        enter("freeze",6)
        reverse = call("nav.back",request=dict(sync=True))
        assert reverse["ambiguous"] and reverse["positions"] == [dict(position=dict(t=2,until=6), confirm=True)]
        assert call("nav.back",revision=reverse["revision"],request=dict(sync=True,choice=0))["position"]["t"] == 2
        fail("NoLocation","nav.enter",id=parent,path=path("none"))
        assert not enter("none",8,openOnly=True)["mapped"]
        call("nav.clear")
        assert call("nav.state")["depth"] == 0
        assert not enter("offline",9,openOnly=True)["mapped"]
        assert call("nav.back")["position"]["t"] == 9
        old_pick = dict(pick="near",note="same",zoom=4)
        call("view", id=child,editor="test.trail/first",settings=old_pick)
        call("view","b",id=child,editor="test.trail/second",settings=dict(pick="near",zoom=3))
        alternate = enter("member",3,member=dict(collection="extra",key="outside"))
        assert alternate["selectionPath"] == "/other/@outside"
        assert call("state")["view"]["settings"] == old_pick
        call("nav.back")
        rate = enter("rate",1,rate=44100,signal="audio")
        assert rate["position"]["t"] == 442 and rate["member"] == dict(collection="main",key="lead")
        assert rate["selectionPath"] == "/rows/@lead" and "selectionAmbiguous" not in rate
        assert c.call("read",space=space,id=child,path=rate["selectionPath"])["value"]["$id"] == "lead"
        new_pick = dict(pick="lead",note="",zoom=4)
        assert call("state")["view"]["settings"] == new_pick
        assert call("state","b")["view"]["settings"] == dict(pick="near",zoom=3)
        assert enter("member",3,"b",member=dict(collection="alias",key="near"))["selectionPath"] == "/rows/@near"
        assert call("state","b")["view"]["settings"] == dict(pick="near",zoom=3)
        call("nav.back","b")
        assert call("nav.enter", id=child,path=path("rate"))["position"]["t"] == 883
        assert call("nav.back",request=dict(sync=True))["position"]["t"] == 442
        assert call("state")["view"]["settings"] == new_pick
        assert call("nav.back",request=dict(sync=True))["position"]["t"] == 1
        multi = enter("member",3,member=dict(collection="extra",key="near"))
        assert multi["selectionPath"] == "/other/@near"
        assert call("state")["view"]["settings"] == new_pick
        call("nav.back")
        same = enter("member",3,member=dict(collection="main",key="near"))
        assert same["selectionPath"] == "/rows/@near"
        assert call("state")["view"]["settings"] == dict(pick="near",note="",zoom=4)
        assert call("nav.back",request=dict(sync=True))["member"] == dict(collection="main",key="near")
        # A missing public key must not silently focus another collection or a private row.
        for key in ("lead","private"):
            fail("MissingLocationMember","nav.enter",id=parent,path=path("member"),
                 request=dict(member=dict(collection="extra",key=key)))
        fail("InvalidLocationMember","nav.enter",id=parent,path=path("member"),request=dict(member="near"))
        enter("member",3,member=dict(collection="main",key="near"))
        call("nav.back")
        enter("near",4)
        assert call("nav.enter", id=child,path="/passthrough")["position"]["t"] == 2
        assert call("nav.back",request=dict(sync=True,position=dict(t=70)))["position"]["t"] == 70
        assert call("nav.back")["position"]["t"] == 4
        assert disk.stamp(env) == stamp
        assert call("state")["revision"] == initial
        assert call("state")["comps"][str(parent)]["values"]["level"] == 0

        enter("near",5)
        reordered = list(reversed(rows))
        edit(reordered)
        fail("StaleRevision", "nav.back", revision=initial)
        assert call("nav.back",request=dict(sync=True,position=dict(t=4)))["position"]["t"] == 6
        enter("near",5)
        edit([row("near",leaf)]+rows[1:])
        assert not call("nav.state")["history"][0]["linked"]
        fail("StaleReference", "nav.back", request=dict(sync=True,position=dict(t=4)))
        old = call("nav.back")
        assert old["id"] == parent and old["position"]["t"] == 5 and not old["linked"]
        enter("near",3)
        edit(rows[1:])
        assert not call("nav.back")["linked"]
        restored = call("state")["view"]
        assert restored["settings"] == dict(pick="",zoom=2), restored
        enter("far",20)
        c.call("delete",space=space,id=parent)
        fail("MissingComposition","nav.back")
        assert call("nav.clear")["depth"] == 0
        c.call("undo",space=space)
        enter("far",20)
        c.call("close",space=space)
        space = c.call("open",environment="trail")["space"]
        assert call("nav.state")["depth"] == 0
    return dict(rejected=rejected, nonTemporalRows=[4,14,24,27,17,7], nested_t=[12,10,8], sync_t=[9,11,13],
                audio_grid=44100, stop_interval=[2,6], preserved_anchor=3,
                unchanged_disk=True, repaired_selection=True, view_isolation=True,
                public_member=rate["selectionPath"], duplicate_keys=[multi["selectionPath"],same["selectionPath"]],
                labels_are_not_ids=True, private_ignored=True,
                focus_before=old_pick,focus_after=new_pick,other_view_untouched=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as root:
        outcome = check(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), Path(root))
        report = json.dumps(outcome, ensure_ascii=False, indent=2)
        (Path(os.environ["CUTRANS_PROOF_DIR"]) / "navigation79.json").write_text(report+"\n")
        print(report)
