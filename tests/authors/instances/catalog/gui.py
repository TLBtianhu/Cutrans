"""Attach to the signed, silent desktop while the menu and resource panel are in use."""
import json
import os
import subprocess
import time


def wait_for(path, proc):
    deadline = time.monotonic() + 25
    while True:
        try:
            return {row["id"]: row for row in json.loads(path.read_bytes())}
        except (FileNotFoundError, UnicodeDecodeError, json.JSONDecodeError):
            pass  # The desktop may still be writing the target list.
        if proc.poll() is not None or time.monotonic() > deadline:
            raise RuntimeError(f"desktop did not reach {path.name}")
        time.sleep(0.01)


def desktop_run(folder, proof, host, desktop, home, old, new, count, revision, dark, *, meter, observe, flush):
    from client import Client
    theme = "dark" if dark else "light"
    width = 800 if dark else 1100
    path = folder / theme
    path.mkdir()
    before, ready, panel, done = (path / f"{name}.json" for name in ["before", "ready", "panel", "done"])
    old_id, new_id = ("option/station/" + name.replace("/", "%2F") for name in [old, new])
    menu = proof / f"{theme}-menu.png"
    usage = proof / f"{theme}-resources.png"
    steps = [
        f"resize:{width}x640", "id:composition/2", "id:tab/inspector", "id:field/station",
        f"targets:{before}", f"snap:{menu}", f"id:{new_id}", f"targets:{ready}", "live:1.5",
        "id:tab/tasks", "id:runtime/resources", f"targets:{panel}", f"snap:{usage}",
        "live:0.35", "id:runtime/trim", f"targets:{done}", "live:1",
    ]
    cmd = [desktop, "--silent", "--studio", "--environment", "North",
           f"--nanoui-snapshot={path}/end.png", "--nanoui-script=" + ";".join(steps)]
    if dark:
        cmd.append("--nanoui-dark")
    with subprocess.Popen(cmd, env=dict(os.environ, CUTRANS_HOME=str(home)), stdout=subprocess.PIPE,
                          text=True) as proc:
        try:
            after = wait_for(ready, proc)
            choices = wait_for(before, proc)
            assert choices[old_id]["selected"] and choices[new_id]["available"]
            assert new in after["field/station"]["value"]
            with Client(host, home=home, mode="attach") as c:
                spaces = c.call("env.list")["spaces"]
                space, = [s["space"] for s in spaces if s["environment"] == "North"]
                k = dict(space=space, id=2)
                current = c.call("read", **k)
                assert current["revision"] == revision + 1 and current["value"]["station"] == new
                observe(c, k, count)
                observe(c, k, count)
                warm = meter(c)
                assert 1 <= warm["idle"] <= 2 and warm["hits"] >= 1, warm
                controls = wait_for(panel, proc)
                assert controls["runtime/trim"]["available"]
                details = {key: controls["runtime/" + key]["value"] for key in ("summary", "usage", "device")}
                assert f"闲置 {warm['idle']}" in details["summary"]
                assert f"{warm['bytes'] / 1024:.1f}KiB" in details["usage"]
                assert "0 次回调" in details["device"]
                wait_for(done, proc)
                trimmed = meter(c)
                assert trimmed["idle"] == trimmed["bytes"] == 0 and trimmed["destroys"] == warm["creates"], trimmed
                observe(c, k, count)
                rebuilt = meter(c)
                assert rebuilt["creates"] == warm["creates"] + 1 and rebuilt["idle"] == 1
                assert current == c.call("read", **k)
                assert flush(c, space) == revision + 1
            out, _ = proc.communicate(timeout=20)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
    assert proc.returncode == 0, out
    summary = json.loads(out)
    assert summary["space"] == space and summary["id"] == 2 and not summary["layoutIssue"]
    assert summary["revision"] == current["revision"] and not summary["device"]["creates"]
    assert menu.read_bytes().startswith(b"\x89PNG") and usage.read_bytes().startswith(b"\x89PNG")
    return dict(theme=theme, width=width, height=640, selected=new, previous=old,
                screenshot=menu.name, resourcePanel=usage.name,
                space=space, revision=current["revision"], count=count,
                panelText=details, warm=warm, afterTrim=trimmed, rebuilt=rebuilt, audioCallbacks=summary["callbacks"])
