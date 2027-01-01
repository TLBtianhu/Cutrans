"""Check automatic framing and both uses of the same background action in NanoUI."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import disk
from desktop.geometry import surface
from editing.cut_slow import options, save, sha
from service_fixture import prepare_services


SOURCE = r"""
#include "Cutrans.h"

CTV ct_render(CT *c, CTV values) {
    int w = c->number(c->get(c->request, "width"));
    int h = c->number(c->get(c->request, "height"));
    void *bytes;
    CTV image = c->buffer(c, (size_t)w*h*4, &bytes);
    if (!image) return NULL;
    uint8_t *p = bytes;
    for (int y=0; y<h; y++) for (int x=0; x<w; x++) {
        double u = ((x+.5)/w-.5)*ASPECT, v = (y+.5)/h-.5;
        int disk = u*u+v*v < .09;
        *p++ = disk ? 248 : 20;
        *p++ = disk ? 174 : 75;
        *p++ = disk ? 60 : 110;
        *p++ = 255;
    }
    return image;
}

CTV ct_action(CT *c, const char *name, CTV values, CTV args) {
    const char data[] = "proof";
    if (c->outputWrite)
        return c->outputWrite(c, "proof.bin", 0, data, sizeof(data)-1) ? values : NULL;
    void *out;
    CTV bytes = c->buffer(c, sizeof(data)-1, &out);
    if (!bytes) return NULL;
    memcpy(out, data, sizeof(data)-1);
    uint64_t id = c->store(c, "proof.bin", bytes);
    if (!id) return NULL;
    CTV result = c->object(c), next = c->clone(c, values);
    c->put(c, result, "file", c->num(c, id));
    c->put(c, next, "result", result);
    return next;
}
"""


def plugin(work, args, env, name, hint):
    src = work / name
    src.mkdir()
    fmt = name + ".frame"
    request = dict(type="object", fields=dict(
        width=dict(type="integer", min=1, default=640),
        height=dict(type="integer", min=1, default=360), t=dict(type="number", default=0)))
    result = dict(type="object", fields=dict(file=dict(type="asset", title="校样文件")))
    action = dict(title="校样", background=True, output=True, args=dict(type="object", fields={}))
    manifest = dict(abi=49, name=name, title="横屏" if hint is None else "竖屏",
                    projection=fmt, formats={fmt: dict(present="image", request=request)},
                    schema=dict(type="object", fields=dict(result=result)), actions=dict(write=action))
    manifest["actions"]["edit"] = dict(action, title="调整", args=dict(type="object", fields=dict(
        note=dict(type="string", default="initial", title="说明"))))
    if hint is not None:
        manifest["presentation"] = dict(aspect=hint)
    save(src / "plugin.json", manifest)
    (src / "plugin.c").write_text(SOURCE.replace("ASPECT", str(hint or 16/9)))
    archive = work / (name + ".cti")
    subprocess.run([sys.executable, "-B", args.sdk / "pack.py", src, archive], env=env,
                   cwd=work, check=True, stdout=subprocess.DEVNULL)
    return archive


def run(args, work, proof):
    sys.path.insert(0, str(args.sdk))
    from client import Client
    home = work / "user"
    folder = home / "Environments" / "校样"
    env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/",
               CUTRANS_RUNTIME=str(args.runtime), CUTRANS_HOME=str(home))
    prepare_services(args.host, home, env=env)
    report = dict(desktop=sha(args.desktop), host=sha(args.host), frames={})

    def connect():
        c = Client(args.host, mode="isolated", home=home)
        c.env.update(env)
        return c

    with connect() as c:
        for name, hint in (("test.landscape", None), ("test.portrait", .75)):
            c.call("install", path=str(plugin(work, args, env, name, hint)))
        c.call("env.create", environment=folder.name)
        space = c.call("open", environment=folder.name)["space"]
        wide, tall = (c.call("create", space=space, plugin=name)["id"]
                      for name in ("test.landscape", "test.portrait"))
        revision = c.call("env.flush", space=space)["revision"]
    before = disk.stamp(folder)

    def launch(tag, ident, theme, steps, expected=revision, launch_env=env):
        script = ["resize:840x600", "live:0.4", *steps, "live:0.35", f"targets:{work}/{tag}.json"]
        cmd = [args.desktop, "--studio", "--silent", "--environment", folder.name, "--id", str(ident),
               "--nanoui-" + theme, f"--nanoui-snapshot={proof}/output-{tag}.png",
               "--nanoui-script=" + ";".join(script)]
        state = json.loads(subprocess.check_output(cmd, cwd=work, env=launch_env, timeout=60))
        assert state["revision"] == expected and state["id"] == ident and not state["message"], state
        return state

    def rows(tag):
        return {r["id"]: r for r in json.loads((work / (tag + ".json")).read_bytes())}

    def frame(tag, label, ratio):
        controls = rows(tag)
        assert controls["stage/aspect"]["label"] == label, controls["stage/aspect"]
        image = surface(controls, "image/stage")["pixels"]
        bounds = controls["bounds/image/stage"]["pixels"]
        if ratio is None:
            assert image == bounds, (image, bounds)
        else:
            w = min(bounds["w"], bounds["h"] * ratio)
            h = min(bounds["h"], bounds["w"] / ratio)
            assert abs(image["w"] - w) <= 1 and abs(image["h"] - h) <= 1, (image, bounds)
            for axis, size in (("x", "w"), ("y", "h")):
                assert abs(image[axis] - bounds[axis] - (bounds[size] - image[size])/2) <= 1, (image, bounds)
        report["frames"][tag] = dict(label=label, image=image, bounds=bounds)
        return image

    launch("wide", wide, "dark", [])
    landscape = frame("wide", "自动", 16/9)
    assert landscape["h"] < report["frames"]["wide"]["bounds"]["h"]
    steps = [f"targets:{work}/hint.json"]
    for tag in ("fixed", "vertical", "square", "classic", "free", "automatic"):
        steps.extend(["id:stage/aspect", "live:0.2", f"targets:{work}/{tag}.json"])
    state = launch("tall", tall, "light", steps)
    assert state["framing"] is None, state
    for tag, label, ratio in (("fixed", "16:9", 16/9), ("vertical", "9:16", 9/16),
                              ("square", "1:1", 1), ("classic", "4:3", 4/3), ("free", "自由", None)):
        frame(tag, label, ratio)
    portrait = frame("hint", "自动", .75)
    restored = frame("automatic", "自动", .75)
    assert portrait == restored

    output = work / "交付 校样"
    start = ["id:tab/inspector", "id:action/write"]
    tasks = ["live:0.3", "id:tab/tasks", "live:0.55"]
    helper = work / "cancel.dylib"
    subprocess.run(["/usr/bin/clang", "-dynamiclib", "-Wall", "-Wextra", "-Werror",
                    Path(__file__).with_name("output_sheet.m"), "-framework", "AppKit", "-o", helper],
                   check=True, cwd=work)
    launch("cancel", wide, "light", [
        "id:tab/inspector", "id:action/edit", "id:argument/edit/field/note", "chord:cmd+a",
        "type:edited", "key:enter", "id:export/edit", "live:2.0"],
           launch_env=dict(env, DYLD_INSERT_LIBRARIES=str(helper)))
    assert "export/edit" in rows("cancel"), rows("cancel").keys()
    assert rows("cancel")["argument/edit/field/note"]["value"] == "edited", rows("cancel")
    assert disk.stamp(folder) == before
    launch("duplicate", wide, "dark", [
        *start, "id:output/write", f"type:{work}", "key:enter", "id:export/write", "live:0.3"])
    assert rows("duplicate")["output/write"]["value"] == str(work)
    launch("removed", wide, "dark", [
        *start, "id:output/write", f"type:{output}", "key:enter", f"targets:{work}/form.json", f"snap:{proof}/output-form.png",
        "id:export/write", *tasks, f"targets:{work}/export.json", f"snap:{proof}/output-export.png",
        "click:移除记录"])
    form = rows("form")
    assert form["export/write"]["available"] and form["submit/write"]["label"] == "生成素材", form
    exported = rows("export")
    item, = (r for r in exported.values() if r.get("action") == "exported")
    assert item["id"].startswith("output/") and item["value"] == str(output), item
    job = item["id"].split("/", 1)[1]
    assert [k for k in exported if k.startswith("job/")] == [f"job/{job}/discard"], exported
    assert not any(k.startswith(("job/", "output/")) for k in rows("removed"))
    assert disk.files(output) == {"proof.bin": b"proof"}
    assert disk.stamp(folder) == before

    launch("adopted", wide, "light", [
        *start, "id:submit/write", *tasks, f"targets:{work}/pending.json", "click:采纳"], revision + 1)
    pending = rows("pending")
    assert sorted(k.split("/")[-1] for k in pending if k.startswith("job/")) == ["commit", "discard", "preview"]
    with connect() as c:
        space = c.call("open", environment=folder.name)["space"]
        state = c.call("state", space=space)
        assert state["revision"] == revision + 1 and len(state["assets"]) == 1, state
        asset = state["comps"][str(wide)]["values"]["result"]["file"]
        copy = work / "adopted.bin"
        c.call("asset.export", space=space, id=asset, path=str(copy))
        assert copy.read_bytes() == (output / "proof.bin").read_bytes() == b"proof"
    report.update(exportRevision=revision, adoptedRevision=revision+1, asset=asset,
                  sha256=sha(copy), exportSummary=item["label"], cancelledDraft="edited", reusedPathRejected=True)
    save(proof / "output-framing.json", report)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        run(options(), Path(tmp), Path(os.environ["CUTRANS_PROOF_DIR"]))
