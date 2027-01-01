"""Two independent attached clients coordinating an offscreen desktop."""
import json
import shutil
import subprocess as sp
from time import monotonic, sleep

from baseline import PROOF, digest, sha


def until(test, proc):
    limit = monotonic() + 6
    while monotonic() < limit and proc.poll() is None:
        found = test()
        if found:
            return found
        sleep(.02)
    raise TimeoutError(str(test))


def field(path, proc):
    until(path.is_file, proc)
    rows = json.loads(path.read_text())
    return next(x for x in rows if x["id"] == "field/tilt")


def region(raw, w, rect):
    x, y, rw, rh = (rect[k] for k in ["x", "y", "width", "height"])
    return b"".join(raw[(row*w+x)*4:(row*w+x+rw)*4] for row in range(y, y+rh))


def desktop(tmp, draw, n, saved, api):
    app, host, env = api.DESKTOP, api.HEADLESS, api.ENV
    before, checker, edited, after, ready, showing = [
        tmp / (s+".json") for s in ["before","checker","edited","after","ready","showing"]]
    script = [
        "resize:1230x716", f"id:composition/{n}", "id:tab/inspector",
        f"targets:{before}", "live:1.3", "id:field/tilt", "chord:cmd+a", "type:-12",
        "key:enter", "id:tab/stage", "live:1.6", f"snap:{tmp}/gui-first.png",
        "id:stage/backdrop", "live:0.4", f"targets:{checker}", "live:0.8", f"snap:{tmp}/checker.png",
        "id:tab/inspector", f"targets:{edited}", "live:2.1", f"targets:{after}",
        "id:tab/stage", "live:1.3", f"snap:{tmp}/mcp-first.png",
        f"targets:{ready}", "live:1.3", f"targets:{showing}", f"snap:{tmp}/pinned.png",
        "key:escape", "live:0.5",
    ]
    proc = sp.Popen([app, "--studio", "--silent", "--environment", env,
                     f"--nanoui-snapshot={tmp}/restored.png", "--nanoui-script="+";".join(script)],
                    stdout=sp.PIPE, text=True)
    result = {}
    try:
        result["initial"] = field(before, proc)
        assert result["initial"]["value"].startswith("21.")
        with api.Client(host, mode="attach") as a, api.Client(host, mode="attach") as b:
            s = next(it["space"] for it in a.call("env.list")["spaces"] if it["environment"] == env)
            args = dict(space=s, id=n)
            assert a.call("read", **args)["revision"] == saved
            a.call("frame.watch", space=s, enabled=True)

            def stage(revision):
                return next((it for it in b.call("frame.list", space=s)["frames"]
                             if it["desktop"] and it["revision"] == revision and it["id"] == n), None)

            def pool():
                state = a.call("frame.stats", space=s)
                assert state["chargedBytes"] == state["pixelBytes"] + state["metadataBytes"]
                return state

            first = until(lambda: stage(saved + 1), proc)
            logic = a.call("read", **args)
            assert logic["value"] == {"tilt":-12} and logic["revision"] == first["revision"]
            w, h, t = first["sourceWidth"], first["sourceHeight"], first["request"]["t"]
            req = {"width":w, "height":h, "t":t}
            original = api.expected(draw, w, h, t, -12)
            stats_one = pool()
            # Hold three different deliveries to the same scene across the two clients.
            thumb = a.call("observe", **args, observer="survey", viewId="small", request=req,
                           delivery={"encoding":"rgba", "maxWidth":191})
            tw, th = thumb["width"], thumb["height"]
            offsets = [(((y*2+1)*h//(th*2))*w + (x*2+1)*w//(tw*2))*4
                       for y in range(th) for x in range(tw)]
            api.check_rgba(thumb, b"".join(original[p:p+4] for p in offsets))
            point = b.call("frame.point", space=s, frame=thumb["frame"], x=49,y=17)
            assert point["y"]*w+point["x"] == offsets[17*tw+49]//4
            rect = {"x":w//2-170, "y":h//2-120, "width":340, "height":240}
            cut = b.call("observe", **args, observer="detail", viewId="ring", request=req,
                         delivery={"encoding":"rgba", "crop":rect})
            api.check_rgba(cut, region(original, w, rect))
            pin = b.call("frame.get", space=s, frame=thumb["frame"], delivery={"encoding":"rgba"})
            api.check_rgba(pin, original)
            stats_many = pool()
            ids = [it["sourceId"] for it in [first, thumb, cut, pin]]
            assert len(set(ids)) == 1, ids
            assert stats_many["frames"] == 4 and stats_many["blocks"] == 1, stats_many
            assert stats_many["pixelBytes"] == stats_one["pixelBytes"]
            assert stats_one["process"]["copiedBytes"] == stats_many["process"]["copiedBytes"]
            api.release(a, s, thumb["frame"], cut["frame"])
            result["gui_first"] = dict(read=logic, desktop=first, thumbnail=thumb, crop=cut,
                                       full=pin, point=point, one=stats_one, shared=stats_many,
                                       expired=api.expired(b, s, thumb["frame"]), after_release=pool())
            print("GUI first", ids, "pixels", stats_many["pixelBytes"])
            until(checker.is_file, proc)
            unchanged = stage(saved + 1)
            assert unchanged, "desktop frame disappeared on backdrop change"
            pixels = a.call("frame.get", space=s, frame=unchanged["frame"], delivery={"encoding":"rgba"})
            api.check_rgba(pixels, original)
            api.release(a, s, pixels["frame"])
            result["checker"] = pixels
            result["edited"] = field(edited, proc)
            assert result["edited"]["value"].startswith("-12.")
            # The stage is hidden. Compute the new image on MCP before the GUI returns to it.
            mutation = b.call("patch", **args, revision=logic["revision"],
                              patches=[{"op":"replace", "path":"/tilt", "value":36}])
            assert mutation["revision"] == saved + 2, mutation
            lead = b.call("observe", **args, request=req, observer="lead", viewId="new",
                          delivery={"encoding":"none"})
            assert stage(saved+2) is None
            now = api.expected(draw, w, h, t, 36)
            assert now != original and lead["sourceId"] != first["sourceId"]
            stale = a.call("frame.get", space=s, frame=pin["frame"], delivery={"encoding":"rgba"})
            api.check_rgba(stale, original)
            api.release(a, s, stale["frame"])
            status = b.call("env.flush", space=s)
            assert status["revision"] == status["savedRevision"] == saved+2 and not status["pending"]
            result["after_patch"] = field(after, proc)
            assert result["after_patch"]["value"].startswith("36.")
            later = until(lambda: stage(saved + 2), proc)
            print("MCP first", lead, later)
            assert later["sourceId"] == lead["sourceId"]
            checked = a.call("frame.get", space=s, frame=later["frame"], delivery={"encoding":"rgba"})
            api.check_rgba(checked, now)
            assert checked["sourceId"] == lead["sourceId"]
            result["mcp_first"] = dict(patch=mutation, lead=lead, desktop=later, full=checked,
                                       stale=stale, pool=pool(), saved=status, os=api.memory(proc.pid))
            api.release(b, s, checked["frame"], lead["frame"])
            until(ready.is_file, proc)
            # Give the desktop an old cropped image, release both old handles, then inspect it.
            view = a.call("frame.get", space=s, frame=pin["frame"], delivery={"crop":rect, "encoding":"none"})
            shown = b.call("frame.show", space=s, frame=view["frame"], observer=later["observer"])
            api.release(a, s, pin["frame"], view["frame"])
            missing = api.expired(a, s, view["frame"])
            until(showing.is_file, proc)
            dismiss = next(row for row in json.loads(showing.read_text()) if row["id"]=="stage/dismissFrame")
            assert dismiss["available"]
            result["pinned"] = dict(source=view, shown=shown, released=missing, dismiss=dismiss, pool=pool())
            a.call("frame.watch", space=s, enabled=False)
            result["after_watch"] = pool()
            for entry in a.call("frame.list", space=s)["frames"]:
                assert entry["desktop"]
                api.release(b, s, entry["frame"])
            result["all_released"] = pool()
            assert result["all_released"]["chargedBytes"] == 0
    finally:
        try:
            out, _ = proc.communicate(timeout=20)
        except sp.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise
        print("desktop", proc.returncode, out[:320])
    assert proc.returncode == 0
    result["exit"] = json.loads(out.strip().splitlines()[-1])
    assert result["exit"]["reviewFrame"] is None and result["exit"]["revision"] == saved+2
    assert digest(tmp / "mcp-first.png") == digest(tmp / "restored.png")
    assert digest(tmp / "gui-first.png") != digest(tmp / "checker.png")
    for name in ["gui-first", "checker", "mcp-first", "pinned", "restored"]:
        shutil.copyfile(tmp / (name+".png"), PROOF / (name+".png"))
    return result


def reopen(tmp, n, rev, api):
    commands = [api.DESKTOP, "--studio", "--silent", "--environment", api.ENV,
                "--nanoui-dark", f"--nanoui-snapshot={tmp}/reopen.png",
                f"--nanoui-script=resize:920x630;id:composition/{n};id:tab/inspector;"
                f"targets:{tmp}/dark.json;id:tab/stage;live:0.7"]
    out = sp.check_output(commands, text=True)
    state = json.loads(out.strip().splitlines()[-1])
    angle = next(it for it in json.loads((tmp / "dark.json").read_text()) if it["id"]=="field/tilt")
    assert state["revision"] == rev and state["id"] == n and angle["value"].startswith("36.")
    shutil.copyfile(tmp / "reopen.png", PROOF / "reopen.png")
    with api.Client(api.HEADLESS, mode="isolated") as c:
        s = c.call("open", environment=api.ENV)["space"]
        check = c.call("read", space=s, id=n)
        assert check["value"] == {"tilt":36} and check["revision"] == rev
        shot = c.call("observe", space=s, id=n, delivery={"encoding":"rgba"})
        ref = json.loads((PROOF / "baseline.json").read_text())["cases"][2]
        import base64
        assert sha(base64.b64decode(shot["rgba"])) == ref["rgba"]
        api.release(c, s, shot["frame"])
        return dict(gui=state, field=angle, mcp=check, rgba=ref["rgba"], status=c.call("env.status", space=s))
