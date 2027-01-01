"""End-to-end ABI tests for non-JSON projections, staging and terminal media."""
import base64
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services

ROOT = Path(__file__).resolve().parents[3]


def check(exe, runtime, root):
    sdk = shutil.copytree(ROOT / "sdk", root / "SDK")
    sys.path.insert(0, str(sdk))
    from client import Client, ToolError

    def pack(name, code, **manifest):
        src = root / name
        src.mkdir()
        (src / "plugin.c").write_text('#include "Cutrans.h"\n' + code)
        (src / "plugin.json").write_text(json.dumps(dict(name=name, title=name, abi=49, **manifest)))
        archive = root / (name + ".cti")
        subprocess.run([sys.executable, "-B", sdk / "pack.py", src, archive],
                       cwd=root, stdout=subprocess.DEVNULL, check=True)
        return str(archive)

    def fields(**children):
        return dict(type="object", fields=children)

    # The sink forwards the requested dimensions to its AV source. The byte
    # projection itself is independent of output size and sample count.
    media = fields(width=dict(type="integer", default=1, min=1), height=dict(type="integer", default=1, min=1),
                   rate=dict(type="integer", default=48000, min=1), frames=dict(type="integer", default=1, min=1))

    # Only the resource carries the pixel. The consumer must wait once,
    # including when it retrieves the same handle twice.
    source = pack("sample.input", r"""
#include <stdlib.h>
static void ready(void *p) { ++*(unsigned char *)p; }
CTV expand(CT *c, int byte) { return c->num(c, 2 * byte); }
CTV ct_render(CT *c, CTV values) {
    unsigned char byte = 5;
    uint64_t id = c->number(c->get(values, "file"));
    if (id) {
        size_t size;
        const unsigned char *data = c->data(c->asset(c,id), &size);
        if (size != 1 || data != c->data(c->asset(c,id), NULL)) return c->fail(c,"asset mismatch");
        byte = *data;
    }
    unsigned char *ptr = malloc(1);
    if (!ptr) return c->fail(c,"allocation failed");
    *ptr = byte;
    CTV out = c->resource(c,"sample.byte",ptr,1,free,ready);
    if (!out) free(ptr);
    return out;
}
CTV ct_action(CT *c, const char *name, CTV values, CTV args) {
    CTV id = c->get(args,"file"), next = c->clone(c,values);
    size_t size;
    const unsigned char *data = c->data(c->asset(c,c->number(id)),&size);
    if (size != 1 || *data != 31) return c->fail(c,"staged asset missing");
    c->put(c,next,"file",id);
    return next;
}
""", formats={"sample.byte": {}}, projection="sample.byte", schema=fields(file=dict(type="asset")),
                  actions=dict(use=dict(title="use", args=fields(file=dict(type="asset", required=True)))))
    editor = pack("sample.edit", r"""
CTV ct_draw(CT *c, CTV values, CTV view) {
    void *data;
    return c->buffer(c,4,&data);
}
CTV ct_interact(CT *c, CTV values, CTV view, CTV event, CTV gesture) {
    CTV reply = c->object(c);
    if (strcmp(c->text(c->get(event,"phase")), "down")) return reply;
    void *data;
    CTV bytes = c->buffer(c,1,&data);
    *(unsigned char *)data = 31;
    CTV args = c->object(c), action = c->object(c);
    c->put(c,args,"file",c->num(c,c->store(c,"sample.bin",bytes)));
    c->put(c,action,"args",args);
    c->put(c,action,"name",c->str(c,"use"));
    c->put(c,reply,"action",action);
    if (c->number(c->get(view,"invalid"))) c->put(c,reply,"values",values);
    return reply;
}
""", requires=["sample.input"], editors=dict(main=dict(
        target="sample.input", title="edit", pointer=True, schema=fields(invalid=dict(type="boolean")),
        **{"as": "image"})))
    receiver = pack("sample.receiver", r"""
CTV ct_play(CT *c, CTV projection) {
    unsigned char *p = c->handle(c,projection,"sample.byte");
    if (!p || p != c->handle(c,projection,"sample.byte")) return c->fail(c,"resource mismatch");
    CT *bound = NULL;
    CTV (*expand)(CT *, int) = c->symbol(c,"sample.input","expand",&bound);
    if (!expand || !bound) return c->fail(c,"missing input binding");
    CTV out = c->object(c), audio = c->object(c);
    void *data;
    CTV pcm = c->buffer(c,4,&data);
    *(float *)data = c->number(expand(bound,*p))/256.0;
    c->put(c,audio,"pcm",pcm);
    c->put(c,audio,"channels",c->num(c,1));
    c->put(c,audio,"latency",c->num(c,3));
    c->put(c,out,"image",c->buffer(c,4,&data));
    c->put(c,out,"audio",audio);
    return out;
}
CTV ct_render(CT *c, CTV values) {
    uint64_t id = c->number(c->get(values,"source"));
    const char *fmt = c->format(c,id);
    if (!fmt || strcmp(fmt,"sample.byte")) return c->fail(c,"bad format");
    return ct_play(c,c->read(c,id,NULL));
}
""", requires=["sample.input"], formats={"sample.av": dict(present="av", request=media)}, projection="sample.av",
                    schema=fields(source=dict(type="ref", format="sample.byte", required=True)),
                    player={"for": "sample.byte", "as": "av"})
    sink = pack("sample.sink", r"""
CTV ct_render(CT *c, CTV values) {
    uint64_t other = c->number(c->get(values,"other"));
    if (other) c->asset(c,other);
    else if (c->number(c->get(values,"undeclared"))) {
        CT *bound = NULL;
        c->symbol(c,"sample.input","expand",&bound);
    }
    else c->read(c,c->number(c->get(values,"source")),NULL);
    return c->object(c);
}
""", requires=["sample.receiver"], formats={"sample.value": dict(present="value", request=media)}, projection="sample.value",
                schema=fields(source=dict(type="ref", format="sample.av", required=True),
                              undeclared=dict(type="boolean"), other=dict(type="integer")))
    prepare_services(exe, root / 'home', runtime=runtime)
    client = Client(exe, home=root / "home", mode="isolated")
    client.env.update(CUTRANS_RUNTIME=str(runtime), HOME=str(root), TMPDIR=str(root) + "/")
    with client as c:
        for archive in (editor, sink, source, receiver):
            c.call("install", path=archive)
        s = c.call("blank")["space"]
        request = dict(width=1, height=1, frames=1, rate=48000)

        def call(op, **args):
            return c.call(op, space=s, **args)

        def fail(op, error, owner, **args):
            try:
                call(op, **args)
            except ToolError as exc:
                assert error == exc.payload["err"] and owner in exc.payload["message"], exc
                return
            raise AssertionError(error)

        first = call("create", plugin="sample.input")["id"]
        second = call("create", plugin="sample.receiver", values={"source": first})["id"]
        third = call("create", plugin="sample.sink", values={"source": second})["id"]
        assert "sample.edit" not in call("state")["packages"]

        def observe(value):
            player = call("observe", id=first, player="sample.receiver", request=request)
            downstream = call("observe", id=second, request=request)
            assert player["image"] == downstream["image"]
            assert base64.b64decode(player["image"])[:8] == b"\x89PNG\r\n\x1a\n"
            assert player["audio"] == downstream["audio"] and player["latency"] == 3
            assert struct.unpack("<f", base64.b64decode(player["audio"])[-4:])[0] == (value + 1) / 128
            assert call("observe", id=third, request=request)["value"] == {}

        observe(5)
        saved = call("state")
        for ending in ("invalid", "cancel", "up"):
            call("view", id=first, editor="sample.edit/main", settings={"invalid": ending == "invalid"})
            frame = call("observe", id=first, editor="sample.edit/main", request=request)
            event = dict(observation=frame["observation"], x=0, y=0)
            if ending == "invalid":
                fail("pointer", "InvalidInteractionResult", "sample.edit", phase="down", **event)
            else:
                call("pointer", phase="down", **event)
                assert not call("state")["assets"]
                call("pointer", phase=ending, **event)
            if ending != "up":
                assert call("state")["revision"] == saved["revision"] and not call("state")["assets"]
        assert call("state")["revision"] == saved["revision"] + 1
        assert len(call("state")["assets"]) == 1
        observe(31)
        asset = call("read", id=first)["value"]["file"]
        call("patch", id=third, patches=[dict(op="replace", path="/other", value=asset)])
        fail("observe", "UndeclaredAsset", "sample.sink", id=third, request=request)
        call("undo")
        call("undo")
        observe(5)
        # The sink ignores read errors. A mismatched intermediate image
        # must still be rejected with the original producer's identity.
        fail("observe", "InvalidRGBALength", "sample.receiver", id=third, request={**request, "width": 2})
        call("patch", id=third, patches=[dict(op="replace", path="/undeclared", value=True)])
        fail("observe", "UndeclaredDependency", "sample.sink", id=third, request=request)
    return dict(assets_after_commit=1, latency=3, samples=[6/128, 32/128, 6/128],
                rejected=["InvalidInteractionResult", "UndeclaredAsset", "InvalidRGBALength", "UndeclaredDependency"])


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as temp:
        os.environ["TMPDIR"] = temp
        result = check(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), Path(temp))
        report = json.dumps(result, indent=2)
        (Path(os.environ["CUTRANS_PROOF_DIR"]) / "evaluation32.json").write_text(report + "\n")
        print(report)
