"""A view mounted in NanoUI may have a non-round page origin set via MCP."""
import argparse
from itertools import product
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from editing import timeline_axes as timeline
from desktop.geometry import plot_point


def check(base, work, proof):
    sdk = timeline.copy_sdk(base / "SDK", work / "sdk")
    sys.path.insert(0, str(sdk))
    from client import Client
    gui = base / timeline.app / timeline.binary
    host = gui.with_name(timeline.headless.name)
    home = work / "home"
    env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/",
               CUTRANS_HOME=str(home), CUTRANS_SERVICES=str(base / "Plugins"))
    env.pop("CUTRANS_RUNTIME", None)
    timeline.prepare_services(host, home, env=env)

    def connect(mode):
        c = Client(host, home=home, mode=mode)
        c.env = env
        return c

    with connect("isolated") as c:
        for path in timeline.package(work, sdk, env):
            c.call("install", path=path)
        c.call("env.create", environment="边缘")
        space = c.call("open", environment="边缘")["space"]
        ident = c.call("create", space=space, plugin="lab.pulse", values=dict(tracks=[]))["id"]
        c.call("env.flush", space=space)

    root = home / "Environments" / "边缘"
    before = timeline.disk.stamp(root)
    cmd = [gui, "--studio", "--silent", "--environment", "边缘", "--id", str(ident)]

    def launch(steps, shot):
        return cmd + ["--nanoui-script=resize:1280x740;" + steps, f"--nanoui-snapshot={shot}"]

    def items(path):
        return {r["id"]: r for r in json.loads(path.read_bytes())}

    layout = work / "geometry"
    subprocess.run(launch(f"live:0.4;targets:{layout}", work / "geometry.png"),
                   env=env, cwd=work, check=True, stdout=subprocess.DEVNULL, timeout=25)
    data = {}
    pages = (("ruler", .014), ("waveform", .016))
    for (control, first), fraction in product(pages, (0, .5, 1)):
        case = f"{control}-{fraction}"
        key = "transport/" + control
        at = plot_point(items(layout)[key], fraction)
        ready, page, clicked = [work / f"{case}-{name}" for name in ("ready", "page", "clicked")]
        steps = f"live:0.3;targets:{ready};live:2;targets:{page};at:{at};live:0.35;targets:{clicked};live:0.5"
        with subprocess.Popen(launch(steps, proof / (case + ".png")), env=env, cwd=work,
                              stdout=subprocess.PIPE) as p:
            try:
                deadline = time.monotonic() + 15
                while not ready.exists() or not ready.stat().st_size:
                    assert p.poll() is None and time.monotonic() < deadline
                    time.sleep(.01)
                with connect("attach") as c:
                    space = c.call("open", environment="边缘")["space"]
                    who = dict(space=space, observer="stage-1", viewId="stage")
                    view = c.call("view.attach", **who)
                    c.call("view.update", **who, position={"t": 4.5}, generation=view["generation"],
                           states={"timeline": dict(type="ct.timeline/range", value=dict(first=first, span=10))})
                    while not clicked.exists() or not clicked.stat().st_size:
                        assert p.poll() is None and time.monotonic() < deadline
                        time.sleep(.01)
                    shared = c.call("view.attach", **who)
                state = json.loads(p.communicate(timeout=20)[0])
                assert p.returncode == 0 and not state["message"] and state["revision"] == 1
            finally:
                if p.poll() is None:
                    p.terminate()
                    p.wait(timeout=10)
        shown = items(page)
        assert plot_point(shown[key], fraction) == at and shown["transport/ruler"]["value"] == "4.500 s"
        plot = shown[key]["plot"]
        assert (plot["a"], plot["b"]) == (first, first + 10), plot
        data[case] = dict(first=first, text=shown["transport/ruler"]["label"], fraction=fraction,
                          plot=plot, click=at,
                          picked=state["time"], after=state["rulerFirst"], position=shared["position"],
                          timeline=shared["states"]["timeline"]["value"])
        assert before == timeline.disk.stamp(root)
    print(data)
    timeline.save(proof / "results.json", dict(gui=timeline.sha(gui), trials=data))
    for trial in data.values():
        first = trial["first"]
        assert trial["picked"] == first + trial["fraction"] * 10, trial
        assert trial["position"]["t"] == trial["picked"], trial
        assert trial["timeline"] == dict(first=trial["after"], span=10), trial
        assert trial["after"] == (10 if trial["fraction"] == 1 else first), trial
        assert trial["text"] == f"播放尺 {first}–{first + 10} s", trial


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, required=True)
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / "page"
    proof.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as temp:
        check(parser.parse_args().release.resolve(), Path(temp), proof)
