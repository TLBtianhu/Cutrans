"""Build public fixture packages and run an offscreen NanoUI task panel."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from freeze import release, compiler


def main():
    if len(sys.argv) > 1:
        exe = Path(sys.argv[1]).resolve()
    else:
        prefix = Path(os.environ["CUTRANS_TASK_DIR"]) / "build"
        subprocess.run(["zig", "build", "--build-file", HERE / "build.zig", "tasks", "-j2",
                        "--prefix", prefix], cwd=ROOT, check=True)
        exe = prefix / "bin/cutrans-tasks"
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as temp:
        root = Path(temp)
        env = dict(os.environ, CUTRANS_HOME=str(root / "user"),
                   CUTRANS_RUNTIME=os.environ.get("CUTRANS_RUNTIME", str(release / "Runtime" / compiler)), TMPDIR=temp + "/", HOME=temp)
        sdk = shutil.copytree(ROOT / "sdk", root / "sdk")
        demo = shutil.copytree(ROOT / "tests/system/fixtures/jobs.demo", root / "demo")
        av = root / "av"
        av.mkdir()
        manifest = {
            "name": "test.proof", "title": "校样", "abi": 49,
            "formats": {"test.media": {"present": "av", "request": {
                "type": "object", "fields": {
                    "t": {"type": "number", "default": 0},
                    "width": {"type": "integer", "default": 640, "min": 1},
                    "height": {"type": "integer", "default": 360, "min": 1},
                    "rate": {"type": "integer", "default": 48000, "min": 1},
                    "frames": {"type": "integer", "default": 2048, "min": 1},
                }}}},
            "projection": "test.media",
            "schema": {"type": "object", "fields": {"done": {"type": "boolean"}}},
            "actions": {"make": {"title": "生成波形", "background": True,
                                 "args": {"type": "object", "fields": {}}}},
        }
        (av / "plugin.json").write_text(json.dumps(manifest))
        (av / "plugin.c").write_text(r"""
#include "Cutrans.h"
CTV ct_action(CT *c, const char *action, CTV values, CTV args) {
    CTV next = c->clone(c, values);
    c->put(c, next, "done", c->boolean(c, 1));
    return next;
}
CTV ct_render(CT *c, CTV values) {
    if (!c->number(c->get(values,"done"))) return c->fail(c, "错误地读取了采纳前的值");
    int w = c->number(c->get(c->request, "width")), h = c->number(c->get(c->request, "height"));
    int frames = c->number(c->get(c->request, "frames"));
    CTV result = c->object(c), audio = c->object(c);
    void *bytes;
    CTV image = c->buffer(c, w*h*4, &bytes);
    uint8_t *p = bytes;
    for (int i=0;i<w*h;i++) {
        *p++ = c->number(c->get(c->request, "t")) < 1 ? 200 : 50;
        *p++ = 20 + (i/w)*100/h;
        *p++ = 75 + (i%w)*120/w;
        *p++ = 255;
    }
    CTV pcm = c->buffer(c, frames*sizeof(float), &bytes);
    float *samples = bytes;
    for (int i=0;i<frames;i++) samples[i] = (i%512 < 128 ? .5f : .25f) * (1 - (i%64)/32.f);
    c->put(c, audio, "channels", c->num(c,1));
    c->put(c, audio, "latency", c->num(c,0));
    c->put(c, audio, "pcm", pcm);
    c->put(c, result, "audio", audio);
    c->put(c, result, "image", image);
    return result;
}
""")
        command = [exe]
        for pkg in (demo, av):
            archive = root / (pkg.name + ".cti")
            subprocess.run([sys.executable, "-B", sdk / "pack.py", pkg, archive], cwd=root,
                           env=env, check=True, stdout=subprocess.DEVNULL)
            command.append(archive)
        subprocess.run(command, cwd=root, env=env, check=True, timeout=40)


if __name__ == "__main__":
    main()
