"""Real desktop process, offscreen NanoUI window, and a separate MCP connection."""
import json
import os
import subprocess
from automation import Pause
from client import Client, ToolError


def desktop(desk, host, home, env, proof, ids, lamps):
    # Hold an uncommitted, whole-table CUT draft in the desktop. Between the
    # two barriers the assistant reorders the table and edits another lamp.
    tmp = home.parent
    draft, result = Pause(tmp), Pause(tmp)
    text = json.dumps({"lamps": lamps}, ensure_ascii=False, separators=(",", ":"))
    script = ";".join([
        "resize:1000x680", f"id:composition/{ids['day']}", "id:tab/cut",
        "id:cut/text", "chord:cmd+a", "type:" + text, draft.step,
        "id:cut/commit", result.step,
        "id:tab/stage", f"id:composition/{ids['scene']}", "live:0.25",
    ])
    args = [desk, "--studio", "--silent", "--environment", env,
            f"--nanoui-script={script}", f"--nanoui-snapshot={proof / 'desktop.png'}"]
    proc = subprocess.Popen(args, env=dict(os.environ, CUTRANS_HOME=str(home)),
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        draft.wait(proc)
        with Client(host, home=home, mode="attach") as c, Client(host, home=home, mode="attach") as second:
            spaces = c.call("env.list")["spaces"]
            s, = (row["space"] for row in spaces if row["environment"] == env)
            op = dict(space=s, id=ids["day"])
            old = c.call("read", **op)
            assert old["value"]["lamps"][0]["percent"] == 80
            key = "/lamps/@left/percent"
            pending = second.call("read", **op, path=key)
            assert pending["revision"] == old["revision"] and pending["value"] == 80
            rows = list(reversed(old["value"]["lamps"]))
            rows[0]["percent"] = 88
            reply = c.call("patch", **op, revision=old["revision"],
                           patches=[dict(op="replace", path="/lamps", value=rows)])
            draft.resume()
            result.wait(proc)
            merged = c.call("read", **op)
            assert merged["revision"] == reply["revision"] + 1, merged
            assert [(x["$id"], x["percent"]) for x in merged["value"]["lamps"]] == [
                ("right", 88), ("left", 92)], merged
            try:
                second.call("patch", **op, revision=pending["revision"],
                            patches=[dict(op="replace", path=key, value=72)])
            except ToolError as exc:
                assert exc.payload["err"] == "Conflict", exc.payload
                conflict = exc.payload
            else:
                raise AssertionError("Stale edit to the left lamp succeeded")
        with Client(host, home=home, mode="attach") as reconnect:
            assert reconnect.call("read", **op) == merged
        result.resume()
        report = dict(syncPoints=2, space=s, revisions=[old["revision"], reply["revision"], merged["revision"]],
                    lamps=merged["value"]["lamps"], conflict=conflict)
    except BaseException:
        proc.kill()
        proc.communicate()
        raise
    else:
        try:
            stdout, stderr = proc.communicate(timeout=12)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise
        if proc.returncode:
            raise RuntimeError(f"Desktop failed {stdout[-500:]} {stderr[-1000:]}")
        return report
