"""python3 -B probe.py 'out/releases/Cutrans 0.49 · 构建 116' in a managed task."""
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def probe(c):
    space = c.call("blank")["space"]
    ident = c.call("create", space=space, plugin="author.ruler")["id"]
    target = dict(space=space, id=ident)
    left = dict(space=space, observer="author", viewId="ruler")
    right = dict(space=space, observer="reviewer", viewId="ruler")
    for view in (left, right):
        c.call("view.create", **view, id=ident)
    base = c.call("read", **target, path="/position")["revision"]
    evidence = []

    def canvas(edge, preview=False):
        frame = c.call("observe", **left, id=ident, editor="author.ruler/bar",
                       request=dict(width=100, height=10), delivery=dict(encoding="rgba"))
        assert frame["pointer"] and frame["preview"] is preview and frame["observation"] > 0
        row = bytes([0, 180, 140, 255]) * edge + bytes([20, 30, 40, 255]) * (100 - edge)
        assert base64.b64decode(frame["rgba"]) == row * 10
        return frame["observation"]

    def progress(committed, revision, draft=None):
        read = c.call("read", **target, path="/position")
        assert (read["value"], read["revision"]) == (committed / 100, revision), read
        for view, opts in ((left, {}), (left, dict(preview=True)), (right, dict(preview=True))):
            active = view == left and bool(opts) and draft is not None
            r = c.call("observe", **view, id=ident, **opts)
            assert r["value"] == {"percent": draft if active else committed}, r
            if opts:
                assert r.get("preview") is active, r
            assert r["revision"] == revision, r
        evidence.append(dict(committed=committed, draft=draft, revision=revision))

    def point(phase, x, **opts):
        r = c.call("pointer", **left, observation=obs, phase=phase, x=x, y=4, **opts)
        expected = dict(id=ident, observation=obs, revision=base, preview=True)
        if opts.get("includeValues"):
            expected["values"] = dict(position=x / 100, note="未改的备注")
        assert r == expected, r
        evidence.append(dict(phase=phase, x=x, **opts, response=r))

    obs = canvas(25)
    point("down", 35)
    point("drag", 50)
    progress(25, base, 50)
    point("drag", 75, includeValues=True)
    point("drag", 80)
    assert canvas(80, True) == obs
    progress(25, base, 80)
    cancelled = c.call("pointer", **left, observation=obs, phase="cancel")
    assert cancelled == dict(id=ident, cancelled=True, revision=base), cancelled
    evidence.append(cancelled)
    progress(25, base)
    obs = canvas(25)
    point("down", 40, includeValues=True)
    point("drag", 65, includeValues=False)
    progress(25, base, 65)
    up = c.call("pointer", **left, observation=obs, phase="up", x=90, y=4)
    assert up == dict(id=ident, revision=base + 1), up
    evidence.append(up)
    progress(90, up["revision"])
    canvas(90)
    c.call("undo", space=space)
    progress(25, base + 2)
    return evidence


def run(release, root):
    sdk = release / "SDK"
    sys.path.insert(0, str(sdk))
    from client import Client, install_services
    exe = release / "Cutrans 0.49.app/Contents/MacOS/cutrans-headless"
    package = root / "author.ruler.cti"
    home = root / "profile"
    subprocess.run([sys.executable, "-B", sdk / "pack.py", Path(__file__).resolve().parent,
                    package], check=True)
    installed = install_services(exe, home, release / "Plugins", services="mcp")
    with Client(exe, home=home, mode="isolated") as c:
        c.call("install", path=str(package))
        result = dict(release=release.name, services=installed, evidence=probe(c))
    report = Path(os.environ["CUTRANS_PROOF_DIR"]) / "receipt93.json"
    report.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(report)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as work:
        run(Path(sys.argv[1]).resolve(), Path(work))
