"""Run against an installed SDK and its matching application, with a fresh profile."""
import base64
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import zlib

src = Path(__file__).resolve().parent
sdk = Path(sys.argv[1]).resolve()
bin_dir = sdk.parent / 'Cutrans 0.46.app/Contents/MacOS'
proof = Path(os.environ['CUTRANS_PROOF_DIR'])
sys.path.insert(0, str(sdk))
from client import install_services, Client, ToolError


def install(client, tmp):
    for path, name in [(sdk / "deps/ct.media", "media"), (src / "wheel", "wheel"), (src, "slit")]:
        package = tmp / (name + ".cti")
        cmd = [sys.executable, "-B", sdk / "pack.py", path, package]
        if name != "media":
            cmd.extend(["--lib", sdk / "deps/ct.media"])
        subprocess.run(cmd, check=True)
        client.call("install", path=str(package))


def gui(home, tmp, theme, name, commands):
    capture = proof / (name + ".png")
    targets = tmp / (name + ".json")
    p = subprocess.run([bin_dir / 'cutrans', '--studio', '--silent', '--environment', '时序摄影',
                        '--nanoui-' + theme, '--nanoui-snapshot=' + str(capture),
                        '--nanoui-script=' + commands + ';targets:' + str(targets)],
                       env=dict(os.environ, CUTRANS_HOME=str(home)), text=True, capture_output=True, timeout=40)
    if p.returncode:
        print(p.stdout[-2000:], p.stderr[-1200:])
    p.check_returncode()
    rows = json.loads(targets.read_text())
    reply = json.loads(p.stdout)
    available = {r["id"]: r for r in rows if r["available"]}
    report["gui"][name] = {key: reply[key] for key in ("id", "revision", "depth", "time", "route", "message")}
    print(name, report["gui"][name])
    assert not reply["message"]
    return reply, available


# Build 78 observe returns non-interlaced, unfiltered RGBA8 PNG.
def pixels(observation):
    raw = base64.b64decode(observation["image"])
    w, h = observation["width"], observation["height"]
    assert raw[16:29] == struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    at, encoded = 8, bytearray()
    while at < len(raw):
        length, kind = struct.unpack_from(">I4s", raw, at)
        if kind == b"IDAT":
            encoded.extend(raw[at+8:at+8+length])
        at += 12 + length
    data = zlib.decompress(encoded)
    stride = 4*w + 1
    assert len(data) == h * stride and not any(data[::stride])
    return [data[i+1:i+stride] for i in range(0, len(data), stride)]


def expected_error(c, code, op, **kwargs):
    try:
        c.call(op, **kwargs)
    except ToolError as e:
        assert e.payload["err"] == code, e.payload
        report["errors"].append(code)
    else:
        raise AssertionError(f"{op} should have raised {code}")


def check_pixels(c, s, wheel, inner, outer, w, h):
    sample = dict(width=w, height=h, t=0.25)
    image = c.call("observe", space=s, id=outer, request=sample, stats=True)
    assert not image["stats"]["truncated"]
    samples = image["stats"]["samples"]
    output = pixels(image)
    sources = {}
    seen = set()
    for y in range(h):
        for x in range(w):
            q = dict(sample, x=x, y=y)
            for parent, target in ((outer, inner), (inner, wheel)):
                lookup = dict(space=s, id=parent, path="/source")
                found = c.call("locate", **lookup, request=dict(position=q))
                assert found["source"] == target and found["mode"] == "custom"
                hit, = found["positions"]
                assert any(row["id"] == target and row["request"]["t"] == hit["position"]["t"] for row in samples)
                reverse = dict(hit, reverse=True)
                del reverse["label"]
                origin, = c.call("locate", **lookup, request=reverse)["positions"]
                assert all(origin["position"][key] == q[key] for key in ("x","y","t"))
                q = hit["position"]
            seen.add(q["t"])
            if q["t"] not in sources:
                frame = c.call("observe", space=s, id=wheel, request=dict(sample, t=q["t"]))
                sources[q["t"]] = pixels(frame)
            sx, sy = int(q["x"]), int(q["y"])
            assert output[y][4*x:4*x+4] == sources[q["t"]][sy][4*sx:4*sx+4]
    assert seen == {row["request"]["t"] for row in samples if row["id"] == wheel}
    report["frames"].append(dict(width=w, height=h, pixelMatches=w*h, times=sorted(seen)))


def check_mcp(c, tmp):
    install(c, tmp)
    c.call("env.create", environment="时序摄影")
    s = c.call("open", environment="时序摄影")["space"]
    wheel = c.call("create", space=s, plugin="iris.wheel", title="旋转标定靶")["id"]
    inner = c.call("create", space=s, plugin="iris.slit", title="横向五次曝光",
                   values=dict(source=wheel, bands=5, span=1, center=0.68))["id"]
    outer = c.call("create", space=s, plugin="iris.slit", title="纵向三次曝光",
                   values=dict(source=inner, axis="y", bands=3, span=0.5, center=0.45))["id"]
    edge = c.call("create", space=s, plugin="iris.slit", title="右缘七次曝光",
                  values=dict(source=wheel, axis="x", bands=7, span=2, center=1))["id"]
    last = c.call("locate", space=s, id=edge, path="/source",
                  request=dict(position=dict(width=71, height=11, x=70.75, y=3, t=0)))["positions"]
    assert last == [dict(position=dict(x=70.75, y=3, width=71, height=11, t=2), branch="col7",label="第 7 列")]
    options = c.call("locate", space=s, id=edge, path="/source",
                     request=dict(position=dict(width=71, height=11, x=70.75, y=3, t=2), reverse=True))["positions"]
    assert len(options) == 7 and options[-1]["position"]["t"] == 0 and options[0]["position"]["x"] == 9.75
    report["edge"] = options
    for w, h in ((17, 11), (3, 2), (1, 1)):
        check_pixels(c, s, wheel, inner, outer, w, h)
    for i, name in ((wheel, "wheel"), (inner, "horizontal"), (outer, "matrix")):
        obs = c.call("observe", space=s, id=i, request=dict(width=720, height=440))
        (proof / (name + ".png")).write_bytes(base64.b64decode(obs["image"]))

    slot = dict(space=s, observer="iris", viewId="compare")
    path = "/source"
    lookup = dict(space=s, id=outer, path=path)
    hit = c.call("locate", **lookup, request=dict(position=dict(t=0)))
    assert [p["position"]["t"] for p in hit["positions"]] == [0, 0.125, 0.5]
    for request in (dict(position=dict(signal="audio")), dict(branch="row4"),
                    dict(reverse=True, position=dict(width=17, height=11, x=0, y=0)),
                    dict(branch="row1", position=dict(width=17, height=11, x=3, y=3))):
        assert c.call("locate", **lookup, request=request)["positions"] == []
    expected_error(c, "NoLocation", "nav.enter", **slot, id=outer, path=path,
                   request=dict(branch="row4"))
    unclear = c.call("nav.enter", **slot, id=outer, path=path, request=dict(position=dict(t=0)))
    assert unclear["ambiguous"] and unclear["positions"] == hit["positions"]
    assert c.call("nav.state", **slot)["depth"] == 0
    first = c.call("nav.enter", **slot, id=outer, path=path, revision=unclear["revision"],
                   request=dict(position=dict(t=0), choice=1))
    assert (first["id"], first["position"]["t"], first["branch"], first["label"]) == (inner, 0.125, "row2", "第 2 行")
    point = dict(x=60.5, y=2.5, width=101, height=11)
    second = c.call("nav.enter", **slot, id=inner, path=path, request=dict(position=dict(first["position"], **point)))
    assert (second["id"], second["position"]["t"], second["branch"], second["label"]) == (wheel, 0.6875, "col4", "第 4 列")
    assert (second["position"]["x"], second["position"]["y"]) == (59.5, 2.5)
    assert c.call("nav.state", **slot)["depth"] == 2
    assert c.call("nav.state", **dict(slot, viewId="other"))["depth"] == 0
    step = c.call("nav.back", **slot, request=dict(sync=True, position=dict(t=2.0)))
    end = c.call("nav.back", **slot, request=dict(sync=True))
    assert (step["id"], step["position"]["t"], end["id"], end["position"]["t"], end["depth"]) == (inner, 1.4375, outer, 1.3125, 0)
    assert end["revision"] == hit["revision"]
    report["path"] = [first, second, step, end]

    c.call("nav.enter", **slot, id=outer, path=path, request=dict(position=dict(t=0.25), openOnly=True))
    expected_error(c, "NoLocation", "nav.back", **slot, request=dict(sync=True, position=dict(t=2.0)))
    assert c.call("nav.back", **slot)["position"]["t"] == 0.25
    c.call("nav.enter", **slot, id=outer, path=path, request=dict(position=dict(t=1), choice=2))

    def repoint(new_target):
        rev = c.call("read", space=s, id=outer, path=path)["revision"]
        c.call("patch", space=s, id=outer, revision=rev,
               patches=[dict(op="replace", path=path, value=new_target)])

    repoint(wheel)
    expected_error(c, "StaleReference", "nav.back", **slot, request=dict(sync=True, position=dict(t=1)))
    fallback = c.call("nav.back", **slot)
    assert not fallback["linked"] and (fallback["id"], fallback["position"]["t"]) == (outer, 1)
    expected_error(c, "StaleRevision", "nav.enter", **slot, path=path, id=outer,
                   revision=hit["revision"], request=dict(choice=0))
    repoint(inner)
    c.call("env.flush", space=s)
    return wheel, inner, outer, edge, c.call("read", space=s, id=outer, path=path)["revision"]


def check_gui(home, tmp, wheel, inner, outer, edge, revision):
    def test(name, script, item, depth, t, theme="dark"):
        state, controls = gui(home, tmp, theme, name, script)
        assert (state["id"], state["depth"], state["revision"]) == (item, depth, revision)
        if t is not None:
            assert abs(state["time"] - t) < 1e-7
        return state["time"], controls

    start = f"resize:1100x720;id:composition/{outer};id:tab/inspector;id:source/source"
    _, options = test("start", start, outer, 0, 0)
    assert set(options) == {"navigation/cancel", *(f"navigation/choice/{i}" for i in range(3))}
    one = start + ";id:navigation/cancel;id:source/source;id:navigation/choice/1"
    test("inner", one, inner, 1, 0.125, "light")
    two = one + ";id:source/source"
    _, options = test("innerchoices", two, inner, 1, 0.125)
    assert set(options) == {"navigation/cancel", *(f"navigation/choice/{i}" for i in range(5))}
    leaf = two + ";id:navigation/choice/3"
    _, controls = test("leaf", leaf, wheel, 2, 0.6875, "light")
    assert "stage/back" in controls and "stage/syncBack" in controls
    test("iris-narrow", leaf.replace("1100x720", "820x620"), wheel, 2, 0.6875)
    last = f"resize:820x620;id:composition/{edge};id:tab/inspector;id:source/source"
    test("edge", last + ";id:navigation/choice/6", wheel, 1, 2, "light")
    ruler = controls["transport/ruler"]["plot"]
    assert ruler["mapping"] == "linear"
    seek = leaf + f';at:{ruler["x"]+ruler["w"]/2},{ruler["y"]+ruler["h"]/2}'
    t, _ = test("seek", seek, wheel, 2, None, "light")
    assert t > 1 and abs(t - (ruler["a"] + ruler["b"]) * .5) < 1e-7
    test("sync", seek + ";id:stage/syncBack;id:stage/syncBack", outer, 0, t-0.6875)
    test("back", seek + ";id:stage/back;id:stage/back", outer, 0, 0, "light")


report = dict(frames=[], errors=[], gui={})
with TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as directory:
    tmp = Path(directory)
    home = tmp / "profile"
    install_services(bin_dir / 'cutrans-headless', home, sdk.parent / "Plugins")
    with Client(bin_dir / 'cutrans-headless', home=home, mode="isolated") as c:
        ids = check_mcp(c, tmp)
    check_gui(home, tmp, *ids)
    (proof / "iris.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print("PASS", proof)
