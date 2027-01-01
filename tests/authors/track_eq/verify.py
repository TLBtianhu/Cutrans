"""Run with the release folder as argument in a managed Cutrans task."""
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parent
RELEASE = Path(sys.argv[1]).resolve()
SDK = RELEASE / "SDK"
BIN = RELEASE / "Cutrans 0.49.app/Contents/MacOS"
HOST = BIN / "cutrans-headless"
DIST = RELEASE / "Plugins"
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])
ENVIRONMENT = "轨道试验"
sys.path.insert(0, str(SDK))
from client import Client, ToolError, install_services

RATE = 48000
TARGET, SIDE = "tr43", "tr7"
SHARED = "同名轨道 · 现场录音与备用麦克风 · 第一段 · 左侧走廊尽头的固定机位"
REPORT = {}
PACKAGES = ("lab.stems", "lab.shelf", "lab.meter")


def install(home):
    install_services(HOST, home, DIST, services=["mcp", "gui", "encode.png"])
    with Client(HOST, home=home, mode="isolated") as c:
        c.call("install", path=str(DIST / "ct.multitrack.cti"))
        for name in PACKAGES:
            package = home.parent / (name + ".cti")
            subprocess.run([sys.executable, "-B", SDK / "pack.py", ROOT / name, package,
                            "--lib", SDK / "deps/ct.multitrack"], check=True)
            c.call("install", path=str(package))


def row(i):
    return {"$id": f"tr{i}", "name": SHARED if i in (43, 7) else f"轨 {i}", "seed": i,
            "lag": {43: 5, 7: 11}.get(i, 0), "gain": 1}


def observe(c, s, meter, keys, start=-7, frames=31, stats=True):
    return c.call("observe", space=s, id=meter, stats=stats,
                  request=dict(trackKeys=keys, t=start / RATE, rate=RATE, frames=frames))


def experiment(home):
    with Client(HOST, home=home, mode="isolated") as c:
        c.call("env.create", environment=ENVIRONMENT)
        s = c.call("open", environment=ENVIRONMENT)["space"]

        def create(plugin, **values):
            return c.call("create", space=s, plugin=plugin, values=values)["id"]

        stems = create("lab.stems", rows=[row(i) for i in range(100)])
        eq = create("lab.shelf", source=stems, target=TARGET)
        meter = create("lab.meter", source=eq)
        dry = create("lab.meter", source=stems)
        result = observe(c, s, meter, [TARGET])
        return check(c, s, stems, eq, meter, dry, result)


def signal(seed, t, ch):
    return (((seed + 11 + 6 * ch) * t + seed * 9 + ch) % 127 - 63) / 256 + 0.5 * (t == 0)


def expected(amount, side_gain=None, start=-7, frames=31, gain=1):
    out = []
    for t in range(start, start + frames):
        peak = 0 if side_gain is None else max(abs(signal(7, t, ch) * side_gain) for ch in (0, 1))
        for ch in (0, 1):
            x = [gain * signal(43, n, ch) for n in (t - 1, t, t + 1)]
            low = (x[0] + 2 * x[1] + x[2]) / 4
            y = x[1] + amount / (1 + peak) * (x[1] - low)
            out.append(struct.unpack("<I", struct.pack("<f", y))[0])
    return out


def inputs(result, source):
    assert not result["stats"]["truncated"]
    return [(q["trackKeys"], round(q["t"] * RATE), q["frames"])
            for step in result["stats"]["samples"] if step["id"] == source
            for q in [step["request"]]]


def check(c, s, stems, eq, meter, dry, result):
    def get(keys, **kwargs):
        return observe(c, s, meter, keys, **kwargs)

    def patch(i, path, value, op="replace"):
        rev = c.call("read", space=s, id=i)["revision"]
        return c.call("patch", space=s, id=i, revision=rev,
                      patches=[dict(op=op, path=path, value=value)])

    def catalog():
        a, b = (c.call("catalog", space=s, id=i, collection="tracks")["items"] for i in (stems, eq))
        assert a == b
        return a

    def compare(count, single):
        a = get([])["value"]
        b = observe(c, s, dry, [])["value"]
        assert len(a["tracks"]) == len(b["tracks"]) == len(catalog()) == count
        assert a["additive"] == b["additive"] and a["latency"] == b["latency"] == 11
        changes = [x["$id"] for x, y in zip(a["tracks"], b["tracks"]) if x != y]
        assert changes == [TARGET], changes
        assert next(t for t in a["tracks"] if t["$id"] == TARGET) == single
        REPORT[f"tracks{count}"] = dict(changed=changes, passedThrough=count - 1,
                                       peakLatency=a["latency"], additive=a["additive"])

    main = result["value"]["tracks"][0]
    assert main["bits"] == expected(1)
    assert main["latency"] == result["value"]["latency"] == 6
    assert main["channels"] == 2 and main["layout"] == "stereo"
    assert inputs(result, stems) == [([TARGET], -8, 33)]
    compare(100, main)
    REPORT["single"] = dict(input=inputs(result, stems), latency=main["latency"])
    REPORT["invalidKeys"] = {}
    for keys in ([""], [TARGET, TARGET], ["absent"]):
        try:
            get(keys)
        except ToolError as exc:
            REPORT["invalidKeys"][repr(keys)] = exc.payload["err"]
        else:
            raise AssertionError(keys)
    patch(eq, "/side", SIDE)
    result = get([TARGET])
    wet, = result["value"]["tracks"]
    assert wet["bits"] == expected(1, 1) != main["bits"]
    assert wet["latency"] == result["value"]["latency"] == 11
    assert inputs(result, stems) == [([TARGET], -8, 33), ([SIDE], -7, 31)]
    REPORT["sidechain"] = dict(input=inputs(result, stems), latency=wet["latency"])
    pair = get([TARGET, SIDE])
    assert inputs(pair, stems) == inputs(result, stems)
    assert [r["$id"] for r in pair["value"]["tracks"]] == [SIDE, TARGET]
    assert pair["value"]["tracks"][1] == wet
    plain = get(["tr9"])
    assert inputs(plain, stems) == [(["tr9"], -7, 31)]
    assert plain["value"] == observe(c, s, dry, ["tr9"])["value"]
    REPORT["plain"] = dict(input=inputs(plain, stems), latency=plain["value"]["latency"])
    starts = [-7, -6, 0, 9, 24]
    parts = {}
    for i in [3, 0, 2, 1]:
        part = get([TARGET], start=starts[i], frames=starts[i+1] - starts[i])
        parts[i] = part["value"]["tracks"][0]["bits"]
    assert sum((parts[i] for i in range(4)), []) == wet["bits"]
    REPORT["blocks"] = dict(boundaries=starts, order=[3, 0, 2, 1], exactWords=len(wet["bits"]))
    patch(eq, "/bypass", True)
    bypass = get([TARGET])
    assert inputs(bypass, stems) == [([TARGET], -7, 31)]
    assert bypass["value"] == observe(c, s, dry, [TARGET])["value"]
    REPORT["bypass"] = dict(input=inputs(bypass, stems), latency=bypass["value"]["latency"])
    patch(eq, "/bypass", False)
    # No stats on the following calls, so cross-request caching stays enabled.
    def cached():
        return get([TARGET], stats=False)["value"]["tracks"][0]["bits"]

    assert cached() == wet["bits"]
    patch(stems, "/rows/@tr7/gain", 0.5)
    assert cached() == expected(1, 0.5) != wet["bits"]
    patch(stems, "/rows/@tr43/gain", 0.5)
    assert cached() == expected(1, 0.5, gain=0.5)
    patch(stems, "/sum", False)
    before = c.call("read", space=s, id=eq)["value"]
    new_row = row(100)
    del new_row["$id"]
    patch(stems, "/rows/0", new_row, "add")
    added = catalog()[0]
    assert added["name"] == new_row["name"]
    assert c.call("read", space=s, id=eq)["value"] == before
    assert get([added["$id"]])["value"] == observe(c, s, dry, [added["$id"]])["value"]
    compare(101, get([TARGET])["value"]["tracks"][0])
    REPORT["newTrack"] = added
    response = c.call("candidates", space=s, id=eq, path="/target")
    assert response["scope"] == f"#{stems}/tracks"
    options = response["items"]
    assert [item["value"] for item in options] == [r["$id"] for r in catalog()]
    REPORT["sameLabel"] = [x for x in options if x["value"] in (TARGET, SIDE)]
    assert all(r["label"] == f"{SHARED} · @{r['value']}" for r in REPORT["sameLabel"])
    try:
        rev = c.call("read", space=s, id=stems)["revision"]
        c.call("patch", space=s, id=stems, revision=rev,
               patches=[dict(op="remove", path="/rows/@tr7")])
    except ToolError as exc:
        assert exc.payload["err"] == "DanglingMember"
        REPORT["blockedDeletion"] = exc.payload["err"]
    else:
        raise AssertionError("侧链仍绑定，不能删轨")
    assert cached() == expected(1, 0.5, gain=0.5)
    saved = c.call("env.flush", space=s)
    assert saved["revision"] == saved["savedRevision"]
    REPORT["MCP"] = dict(stems=stems, eq=eq, meter=meter, revision=saved["revision"])
    return stems, eq, meter


def desktop(home, stems, eq, meter):
    script = (f"id:composition/{eq};id:tab/inspector;id:field/bypass;"
              f"targets:{home.parent}/targets.json")
    p = subprocess.run([BIN / "cutrans", "--studio", "--environment", ENVIRONMENT, "--silent",
                        f"--nanoui-snapshot={PROOF}/shelf.png", f"--nanoui-script={script}"],
                       env=dict(os.environ, CUTRANS_HOME=str(home)), text=True,
                       capture_output=True, timeout=60)
    assert p.returncode == 0, p.stderr[-1200:]
    gui = json.loads(p.stdout)
    assert gui["id"] == eq and gui["revision"] == REPORT["MCP"]["revision"] + 1, gui
    assert gui["layoutIssue"] == ""
    targets = json.loads((home.parent / "targets.json").read_bytes())
    fields = {t["id"]: t["value"] for t in targets if t["id"].startswith("field/")}
    assert {"field/" + name for name in ["target", "side", "bypass", "amount"]} <= set(fields)
    assert fields["field/target"] == SHARED + " · @" + TARGET
    assert fields["field/side"] == SHARED + " · @" + SIDE
    script = (f"resize:760x560;id:composition/{eq};id:tab/inspector;id:field/side;"
              f"targets:{home.parent}/menu.json;id:filter/side;type:走廊;"
              f"targets:{home.parent}/filtered.json")
    menu = subprocess.run([BIN / "cutrans", "--studio", "--environment", ENVIRONMENT, "--silent",
                           "--nanoui-dark", f"--nanoui-snapshot={PROOF}/menu.png",
                           f"--nanoui-script={script}"], env=dict(os.environ, CUTRANS_HOME=str(home)),
                          text=True, capture_output=True, timeout=60)
    assert menu.returncode == 0, menu.stderr[-1200:]
    narrow = json.loads(menu.stdout)
    assert narrow["revision"] == gui["revision"] and not narrow["layoutIssue"]
    opts = json.loads((home.parent / "menu.json").read_bytes())
    selected, = [t for t in opts if t["id"] == f"option/side:#{stems}/tracks/{SIDE}"]
    assert selected["selected"] and SIDE in selected["label"]
    opts = json.loads((home.parent / "filtered.json").read_bytes())
    filtered = {t["label"]: t["selected"] for t in opts if t["id"].startswith("option/side:")}
    assert filtered == {fields["field/target"]: False, fields["field/side"]: True}, filtered
    REPORT["filtered"] = filtered
    REPORT["sideMenu"] = {k: selected[k] for k in ("id", "label", "selected")}
    with Client(HOST, home=home, mode="isolated") as c:
        s = c.call("open", environment=ENVIRONMENT)["space"]
        assert c.call("read", space=s, id=eq)["value"]["bypass"] is True
        group = observe(c, s, meter, [TARGET])["value"]
        assert group["latency"] == 5
        assert group["tracks"][0]["bits"] == expected(0, gain=0.5)
    REPORT["GUI"] = dict(fields=fields, revision=gui["revision"], latency=group["latency"])


def offline(home, stems, eq, meter):
    directory = home / "Environments" / ENVIRONMENT / "Compositions"
    fx = directory / f"{eq}.cut"
    fx_doc = json.loads(fx.read_bytes())
    fx_doc["values"].update(amount=-0.75, bypass=False)
    fx.write_text(json.dumps(fx_doc, ensure_ascii=False, indent=2) + "\n")
    src = directory / f"{stems}.cut"
    doc = json.loads(src.read_bytes())
    rows = doc["values"]["rows"]
    selected = rows.pop(next(i for i, row in enumerate(rows) if row["$id"] == TARGET))
    selected["name"] = "重排后的轨道"
    rows.insert(0, selected)
    src.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n")
    for _ in range(2):
        with Client(HOST, home=home, mode="isolated") as c:
            s = c.call("open", environment=ENVIRONMENT)["space"]
            assert c.call("read", space=s, id=eq)["value"] == fx_doc["values"]
            cat = c.call("catalog", space=s, id=eq, collection="tracks")["items"]
            assert len(cat) == 101 and cat[0] == {"$id": TARGET, "name": selected["name"]}
            updated = c.call("candidates", space=s, id=eq, path="/side")["items"]
            assert next(r["label"] for r in updated if r["value"] == SIDE) == SHARED
            wet, side = observe(c, s, meter, [SIDE, TARGET])["value"]["tracks"]
            assert side["$id"] == SIDE and wet["$id"] == TARGET and wet["name"] == selected["name"]
            assert wet["bits"] == expected(-0.75, 0.5, gain=0.5)
            status = c.call("env.flush", space=s)
            assert status["revision"] == status["savedRevision"] == REPORT["GUI"]["revision"] + 1
    REPORT["CUT"] = dict(reopened=2, first=cat[0], revision=status["revision"], effect=fx_doc["values"])


if __name__ == "__main__":
    with TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as scratch:
        home = Path(scratch) / "profile"
        install(home)
        stems, eq, meter = experiment(home)
        desktop(home, stems, eq, meter)
        offline(home, stems, eq, meter)
        REPORT["hashes"] = {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
                            for p in sorted(ROOT.glob("lab.*/*")) if p.is_file()}
        proof = json.dumps(REPORT, ensure_ascii=False, indent=2)
        (PROOF / "track_eq.json").write_text(proof + "\n")
        print(proof)
