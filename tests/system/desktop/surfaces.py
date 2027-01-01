"""Two live editor leaves, one named view mounted twice, and an attached MCP peer.

Use dev_task.py run TASK -- python3 -B tests/system/desktop/surfaces.py --desktop ... --host ...
--runtime ... --services ... [--sdk ...]. No factory GUI or image codec is installed.
"""
import argparse
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from desktop.handover import prepare, NAME, EDITOR


GUI = r"""
#include "Workspace.h"
CTV ct_service(CT *c, CTV in) {
    const char *route=c->text(c->get(in,"route"));
    if (!route || !*route) route="pair";
    CTV page=ct_ui(c,"column"), bar=ct_add(c,page,ct_ui(c,"row"));
    ct_ui_number(c,bar,"height",48);
    ct_add(c,bar,ct_link(c,"pair","两份视图","pair"));
    ct_add(c,bar,ct_link(c,"clone","同一视图","clone"));
    ct_add(c,bar,ct_link(c,"one","只留左侧","one"));
    ct_add(c,bar,ct_link(c,"play","播放器","play"));
    ct_add(c,bar,ct_link(c,"missing","缺少来源","missing"));
    CTV pair=ct_add(c,page,ct_ui(c,"row"));
    for (int i=0; i<2; ++i) {
        if (i && !strcmp(route,"one")) break;
        CTV v=ct_add(c,pair,ct_ui(c,"surface"));
        ct_ui_text(c,v,"key",i?"after":"before");
        ct_ui_text(c,v,"observer","compare");
        ct_ui_text(c,v,"cursor","t");
        ct_ui_text(c,v,"viewId",i && strcmp(route,"clone")?"right":"left");
        if (!i && !strcmp(route,"missing")) {
            ct_ui_text(c,v,"viewId","not-yet-created");
            ct_ui_number(c,v,"id",999999);
        }
        CTV position=c->object(c);
        ct_ui_number(c,position,"t",i?1.5:0);
        c->put(c,v,"position",position);
        if (i && !strcmp(route,"play")) ct_ui_text(c,v,"player","demo.dial");
        else ct_ui_text(c,v,"editor","demo.dial/main");
        if (i) ct_ui_number(c,v,"aspect",1.0);
    }
    CTV plan=ct_root(c,page,route);
    c->put(c,plan,"chrome",c->boolean(c,0));
    return plan;
}
"""


def exercise(paths, work, proof):
    sys.path.insert(0, str(paths.sdk))
    from client import Client, ToolError, install_services
    home = work / "profile"
    env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/",
               CUTRANS_HOME=str(home), CUTRANS_RUNTIME=str(paths.runtime), CUTRANS_PROVIDERS="{}")
    install_services(paths.host, home, paths.services, services=["mcp", "canvas"], env=env)

    def connect(mode="attach"):
        client = Client(paths.host, home=home, mode=mode)
        client.env.update(env)
        return client

    (a, b), revision = prepare(paths.sdk, connect, work, env)
    folder = work / "test.pair"
    folder.mkdir()
    (folder / "plugin.json").write_text(json.dumps(dict(abi=46, name=folder.name, title="双画面",
                                                       services=["gui"], uses=["canvas"])))
    (folder / "plugin.c").write_text(GUI)
    package = work / "pair.cti"
    subprocess.run([sys.executable, "-B", paths.sdk / "pack.py", folder, package], env=env,
                   cwd=work, check=True, stdout=subprocess.DEVNULL)
    with connect("isolated") as client:
        client.call("install", path=str(package))
    env["CUTRANS_PROVIDERS"] = json.dumps({"gui": folder.name})

    def command(script, snap):
        return [paths.desktop, "--studio", "--silent", "--environment", NAME, "--id", str(a),
                "--nanoui-dark", "--nanoui-script=" + ";".join(script), "--nanoui-snapshot=" + str(snap)]

    def images(file):
        return {row["id"]: row for row in json.loads(file.read_bytes()) if row["id"].startswith("image/")}

    # Take the point from the actual canvas after placement, including letterboxing.
    probe = ["resize:1280x800", "live:0.25", f"targets:{work}/probe"]
    subprocess.run(command(probe, work / "probe.png"), cwd=work, env=env,
                   check=True, timeout=30, stdout=subprocess.DEVNULL)
    target = images(work / "probe")["image/after"]
    p, scale = target["pixels"], target["deviceScale"]
    assert target["available"] and abs(p["h"] - p["w"]) <= 1, target

    def point(phase, fraction):
        return f'{phase}:{(p["x"] + fraction * p["w"]) / scale},{(p["y"] + p["h"] / 2) / scale}'

    script = ["resize:1280x800", "live:0.3", f"targets:{work}/ready", "live:3",
              f"snap:{proof}/pair.png", point("down", .3), point("move", .55), "live:0.2",
              f"targets:{work}/held", "live:1.25", "up", "live:0.2",
              point("down", .55), point("move", .375), "up", "live:0.45",
              "id:clone", "live:0.3", f"targets:{work}/clone", "live:1.5",
              "id:one", "live:0.2", f"targets:{work}/one", "live:1.2",
              "id:missing", "live:0.35", f"targets:{work}/missing", f"snap:{proof}/missing.png", "live:1",
              "id:play", "live:0.25", f"targets:{work}/play", "live:1.25",
              "id:pair", "resize:840x600", "live:0.35", f"targets:{work}/small", "live:1.1"]
    app = subprocess.Popen(command(script, proof / "narrow.png"), cwd=work, env=env, stdout=subprocess.PIPE)
    report = {}

    def wait(check, label, timeout=10):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            assert app.poll() is None, (label, app.returncode)
            result = check()
            if result:
                return result
            time.sleep(.015)
        raise AssertionError("timeout: " + label)

    def marker(name):
        file = work / name
        wait(lambda: file.exists() and file.stat().st_size, name)
        return images(file)

    try:
        assert marker("ready")["image/after"]["pixels"] == p
        with connect() as client:
            s = client.call("open", environment=NAME)["space"]
            left = dict(space=s, observer="compare", viewId="left")
            right = dict(left, viewId="right")

            def attached(key):
                return client.call("view.attach", **key)

            def counts():
                return [attached(key)["connections"] for key in (left, right)]

            def frame(view, target_id, t, pixel, player=False):
                def match():
                    for f in client.call("frame.list", space=s)["frames"]:
                        if not f["desktop"] or f["observer"] != "compare" or f["viewId"] != view:
                            continue
                        if f["id"] != target_id or f["request"]["t"] != t:
                            continue
                        field, expected = ("player", "demo.dial") if player else ("editor", EDITOR)
                        if f.get(field) != expected:
                            continue
                        assert f["encoding"] == "none" and f["backend"] == "cpu", f
                        try:
                            r = client.call("frame.get", space=s, frame=f["frame"], delivery=dict(
                                crop=dict(x=f["width"] // 2, y=0, width=1, height=1), encoding="rgba"))
                        except ToolError as exc:
                            if exc.payload["err"] == "InvalidFrame":
                                continue
                            raise
                        assert r["encoding"] == "rgba" and r["sourceId"] == f["sourceId"]
                        if r["frame"] is not None:
                            client.call("frame.release", space=s, frame=r["frame"])
                        if list(base64.b64decode(r["rgba"])) == pixel:
                            return dict(f, centerPixel=pixel)
                return wait(match, (view, target_id, t, pixel), 2)

            original = attached(left)
            peer = attached(right)
            assert original["id"] == peer["id"] == a and original["position"]["t"] == 0 and peer["position"]["t"] == 1.5
            assert counts() == [2, 2]
            client.call("frame.watch", space=s, enabled=True)
            client.call("view.update", **right, id=b, position={"t": 6}, generation=peer["generation"])
            client.call("view", **right, id=b, editor=EDITOR, settings={"guides": False})
            report["left"] = frame("left", a, 0, [255, 216, 99, 255])
            report["right"] = frame("right", b, 6, [22, 188, 153, 255])
            original_frame = dict(space=s, frame=report["left"]["frame"])
            point_meta = client.call("frame.point", **original_frame, x=0, y=0)
            assert point_meta["encoding"] == "none" and point_meta["sourceId"] == report["left"]["sourceId"]
            try:
                client.call("frame.get", **original_frame, delivery={"encoding": "png"})
                raise AssertionError("unexpected PNG delivery without an installed encoder")
            except ToolError as exc:
                assert exc.payload["err"] == "MissingService", exc
                report["pngWithoutEncoder"] = exc.payload["err"]
            assert attached(left) == original
            marker("held")
            draft = client.call("observe", **right, id=b, preview=True)["value"]["fraction"]
            assert abs(draft - .55) < .002, draft
            # A remote seek invalidates this local press before mouse-up.
            client.call("view.update", **right, position={"t": 8})
            report["seek"] = frame("right", b, 8, [22, 188, 153, 255])
            assert client.call("state", space=s)["revision"] == revision
            marker("clone")
            report["mirrored"] = counts()
            assert report["mirrored"] == [3, 1]
            n = client.call("read", space=s, id=b)
            assert abs(n["value"]["amount"] - .375) < .002 and n["revision"] == revision + 1, n
            # Unmounting the second GUI must leave another actor's in-flight stroke intact.
            token = client.call("observe", **left, id=a, editor=EDITOR, request={"width": 100, "height": 20},
                                delivery={"encoding": "none"})["observation"]
            client.call("pointer", **left, observation=token, phase="down", x=51, y=5)
            assert set(marker("one")) == {"image/before"}
            report["single"] = counts()
            assert report["single"] == [2, 1]
            client.call("pointer", **left, observation=token, phase="up", x=62, y=5)
            assert set(marker("missing")) == {"image/after"}
            assert not client.call("view.list", space=s, observer="compare", viewId="not-yet-created")["views"]
            report["missingSibling"] = frame("right", b, 8, [33, 42, 58, 255])
            marker("play")
            report["player"] = frame("right", b, 8, [33, 42, 58, 255], player=True)
            small = marker("small")
            assert all(small[k]["available"] for k in ("image/before", "image/after")), small
            assert counts() == [2, 2]
            restored = attached(right)
            assert (restored["id"], restored["position"]["t"]) == (b, 8)
            report["restored"] = frame("right", b, 8, [33, 42, 58, 255])
            report["narrow"] = {k: v["rect"] for k, v in small.items()}
        out, _ = app.communicate(timeout=8)
        assert app.returncode == 0, app.returncode
        end = json.loads(out)
        assert end["revision"] == revision + 2 and not end["message"], end
        with connect("isolated") as check:
            s = check.call("open", environment=NAME)["space"]
            values = [check.call("read", space=s, id=i)["value"]["amount"] for i in (a, b)]
            assert values[0] == .62 and abs(values[1] - .375) < .002, values
            report.update(saved=values, committed=end["revision"] - revision)
    finally:
        if app.poll() is None:
            app.terminate()
            app.wait(timeout=10)
        (proof / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print("双画面、独立视图、共享挂接、跨端手势和重开通过", proof)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for arg in ("host", "desktop", "runtime", "services"):
        parser.add_argument("--" + arg, type=lambda p: Path(p).resolve(), required=True)
    parser.add_argument("--sdk", type=lambda p: Path(p).resolve(),
                        default=Path(__file__).resolve().parents[3] / "sdk")
    proof_dir = Path(os.environ["CUTRANS_PROOF_DIR"]) / "surfaces38"
    proof_dir.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        exercise(parser.parse_args(), Path(tmp), proof_dir)
