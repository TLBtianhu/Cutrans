"""Exercise the public synthesizer contract in a clean user with signed applications."""
import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import struct
import sys
import tempfile
import time
import wave

from build import BANKS, CONTROL, ENGINE, FORMAT, ROOT, build, hashes

DIST = Path(sys.argv[1]).resolve()
SDK = DIST / "SDK"
PLUGINS = DIST / "Plugins"
BIN = DIST / "Cutrans 0.49.app" / "Contents" / "MacOS"
HOST = BIN / "cutrans-headless"
STUDIO = BIN / "cutrans"
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])
sys.path.insert(0, str(SDK))
from automation import Pause
from client import Client, ToolError, install_services

TITLE = "逐字试音"
TEXT = "山风"
COPPER = "atelier.copper/reed"
BRASS = "atelier.brass/reed"
SHORT = "atelier.tails/clip"
LONG = "atelier.tails/hold"
BROKEN = "atelier.broken/bad"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def install(c, path):
    installed = c.call("install", path=str(path))
    assert installed["name"] == path.name.removesuffix(".cti")


def check(out):
    assert hashes() == json.loads((ROOT / "sources.json").read_bytes())
    packages = build(SDK, out)
    home = out / "home"
    services = install_services(HOST, home, PLUGINS, services=["gui", "mcp", "encode.wav", "encode.png"])
    index = json.loads((PLUGINS / "index.json").read_bytes())
    factory = {}

    def add(name):
        if name in factory or name in services:
            return
        for dep in index[name]["requires"]:
            add(dep)
        path = PLUGINS / (name + ".cti")
        assert sha(path.read_bytes()) == index[name]["sha256"]
        factory[name] = path

    add("ct.tts")
    sources = {**factory, **packages, **{k: PLUGINS / (k + ".cti") for k in services}}
    report = dict(sources=hashes(), cti={}, installed={}, samples={}, errors={})
    active = set(factory) | set(services)

    def confirm(c):
        rows = c.call("library")["packages"]
        entries = {p["name"]: p["digest"] for p in rows}
        assert entries.keys() == active, (entries, active)
        assert len(entries) == len(rows)
        for name, digest in entries.items():
            src = sources[name]
            cti = name + ".cti"
            data = (src / cti if src.is_dir() else src).read_bytes()
            [installed] = (home / "Packages" / name).glob("*/" + cti)
            assert installed.read_bytes() == data, name
            assert report["cti"].setdefault(name, sha(data)) == sha(data)
            assert report["installed"].setdefault(name, digest) == digest
            if src.is_dir():
                assert digest == json.loads((src / "package.json").read_bytes())["digest"]
            else:
                assert digest == json.loads(data)["sha256"]

    def candidates(path, provider=ENGINE):
        args = {} if not provider else {"provider": provider}
        return c.call("candidates", **scope, action="synthesize", path=path, args=args)

    def menu(path, expected, provider=ENGINE):
        items = candidates(path, provider)["items"]
        assert items[0]["value"] == ""
        labels = {i["value"]: i["label"] for i in items[1:]}
        assert set(expected) == labels.keys() and len(labels) == len(items) - 1, items
        return labels

    def launch(provider=ENGINE, **options):
        rev = c.call("read", **scope)["revision"]
        args = dict(provider=provider)
        if options:
            args["options"] = options
        key = c.call("job.start", **scope, name="synthesize", args=args, revision=rev)["job"]
        return dict(space=space, job=key)

    def reject(name, provider=ENGINE, **options):
        before = c.call("read", **scope)
        try:
            job = launch(provider, **options)
        except ToolError as e:
            assert name != "badData", e
            report["errors"][name] = e.payload["err"]
        else:
            status = wait_job(c, job)
            assert name == "badData" and status["status"] == "failed", status
            assert "音色" in str(status), status
            report["errors"][name] = status["error"]
            c.call("job.discard", **job)
        assert c.call("read", **scope) == before

    def sample(name, provider=ENGINE, **options):
        job = launch(provider, **options)
        status = wait_job(c, job)
        assert status["status"] == "ready" and status["stagedCount"] == 1, status
        row = c.call("read", **scope)["value"]["segments"][0]
        pcm, recipe = reference(row["text"], provider, **options)
        check_projection(c, job, pcm, preview=True)
        saved = c.call("job.commit", **job)
        assert saved["revision"] == status["baseRevision"] + 1
        c.call("job.discard", **job)
        check_saved(c, scope, out, report, name, pcm, provider, recipe, saved["createdAssets"])
        return sha(pcm)

    with Client(HOST, home=home, mode="isolated") as c:
        for path in factory.values():
            install(c, path)
        c.call("env.create", environment=TITLE)
        space = c.call("open", environment=TITLE)["space"]
        target = c.call("create", space=space, plugin="ct.tts", values={"segments": [dict(text=TEXT)]})["id"]
        scope = dict(space=space, id=target)
        confirm(c)
        menu("/provider", [], None)
        reject("noProvider", "")
        for key in [FORMAT, ENGINE, CONTROL]:
            install(c, packages[key])
            active.add(key)
        confirm(c)
        names = menu("/provider", [ENGINE, CONTROL], None)
        assert all(k in label for k, label in names.items())
        fields = candidates("")["schema"]["fields"]["options"]["fields"]
        assert fields.keys() == {"grain", "gate", "syllableMs"}
        assert candidates("", CONTROL)["schema"]["fields"]["options"]["fields"] == {}
        for name in ("grain", "gate"):
            menu("/options/" + name, [])
        default = sample("none")
        reject("uninstalled", grain=BRASS)
        for key in BANKS:
            install(c, packages[key])
            active.add(key)
        confirm(c)
        grains = menu("/options/grain", [COPPER, BRASS, BROKEN])
        assert all(k in grains[k] for k in [BRASS, COPPER])
        menu("/options/gate", [SHORT, LONG])
        assert sample("implicit") == default
        reject("wrongType", grain=LONG)
        reject("noSuchKey", grain="atelier.brass/missing")
        reject("badData", grain=BROKEN)
        reject("badTime", syllableMs=301)
        reject("staleOptions", CONTROL, grain=COPPER)
        reject("unknownOption", volume=3)
        cases = [
            ("copper", dict(grain=COPPER)),
            ("brass", dict(grain=BRASS)),
            ("short", dict(gate=SHORT)),
            ("brassShort", dict(grain=BRASS, gate=SHORT)),
            ("brassLong", dict(grain=BRASS, gate=LONG)),
            ("slower", dict(grain=BRASS, gate=SHORT, syllableMs=122)),
        ]
        unique = {default, sample("control", CONTROL)}
        for name, options in cases:
            unique.add(sample(name, **options))
        assert len(unique) == 2 + len(cases)
        original = c.call("read", **scope)
        key = original["value"]["segments"][0]["$id"]
        c.call("patch", **scope, revision=original["revision"],
               patches=[dict(op="replace", path=f"/segments/@{key}/text", value="山雨")])
        assert sample("otherWord") != default
        c.call("patch", **scope, revision=c.call("read", **scope)["revision"],
               patches=[dict(op="replace", path=f"/segments/@{key}/text", value=TEXT)])
        assert sample("cleared", grain="", gate="") == default
        # 同名资源并存。只卸载一份，只有真正读取过那份资源的提案应过期。
        survivor = launch(grain=BRASS)
        assert wait_job(c, survivor)["status"] == "ready"
        pending = launch(grain=COPPER)
        assert wait_job(c, pending)["status"] == "ready"
        before = c.call("read", **scope)
        c.call("uninstall", plugin="atelier.copper")
        state = c.call("job.status", **pending)
        assert state["stale"] and "atelier.copper" in state["staleReason"]
        assert not c.call("job.status", **survivor)["stale"]
        check_projection(c, survivor, reference(TEXT, grain=BRASS)[0], preview=True)
        c.call("job.discard", **survivor)
        try:
            result = c.call("job.commit", **pending)
        except ToolError as error:
            report["errors"]["removedBeforeCommit"] = error.payload["err"]
            assert error.payload["err"] == "StaleJob"
        else:
            raise AssertionError(result)
        assert c.call("read", **scope) == before
        c.call("job.discard", **pending)
        active.remove("atelier.copper")
        menu("/options/grain", [BRASS, BROKEN])
        reject("removed", grain=COPPER)
        assert sample("remaining", grain=BRASS) == report["samples"]["brass"]["pcm"]
        install(c, packages["atelier.copper"])
        active.add("atelier.copper")
        confirm(c)
        flush = c.call("env.flush", space=space)
        assert flush["revision"] == flush["savedRevision"]
    expected_errors = dict(noProvider="MissingProvider", uninstalled="MissingPackage",
                           wrongType="ResourceFormatMismatch", noSuchKey="MissingResource",
                           badTime="AboveMaximum", staleOptions="UnknownField",
                           unknownOption="UnknownField", removed="MissingPackage")
    assert all(report["errors"][k] == v for k, v in expected_errors.items())
    gui(out, home, target, flush["revision"])
    pcm, recipe = reference(TEXT, grain=BRASS, gate=SHORT)
    with Client(HOST, home=home, mode="isolated") as c:
        space = c.call("open", environment=TITLE)["space"]
        scope = dict(space=space, id=target)
        confirm(c)
        original = c.call("read", **scope)
        assert original["revision"] == flush["revision"] + 1
        check_saved(c, scope, out, report, "desktop", pcm, ENGINE, recipe)
        for key in [*BANKS, ENGINE, CONTROL, FORMAT]:
            c.call("uninstall", plugin=key)
            active.remove(key)
            if key == ENGINE:
                menu("/provider", [CONTROL], None)
                reject("removedProvider")
                assert report["errors"]["removedProvider"] == "UnavailableProvider"
        confirm(c)
        menu("/provider", [], None)
        assert c.call("read", **scope) == original
        check_saved(c, scope, out, report, "removed", pcm, ENGINE, recipe)
        export = out / "export"
        c.call("env.export", space=space, path=str(export))
        deps = json.loads((export / "environment.json").read_bytes())["plugins"]
        assert deps.keys() == factory.keys(), deps
        assert all(report["installed"][k] == v for k, v in deps.items())
        report["dependencies"] = deps
    reopen(out, home, target, recipe)
    with Client(HOST, home=home, mode="isolated") as c:
        space = c.call("open", environment=TITLE)["space"]
        scope = dict(space=space, id=target)
        confirm(c)
        assert c.call("read", **scope) == original
        check_saved(c, scope, out, report, "reopened", pcm, ENGINE, recipe)
    assert all(report["samples"][key] == report["samples"]["brassShort"]
               for key in ["desktop", "removed", "reopened"])
    report["revision"] = original["revision"]
    report["recipe"] = recipe
    report["desktop"] = ["options.png", "reopened.png"]
    (PROOF / "result.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    print("桌面和 MCP 校验通过", report["revision"], report["errors"], PROOF / "result.json")


def wait_job(c, job):
    end = time.monotonic() + 30
    while True:
        status = c.call("job.status", **job)
        if status["status"] not in ("queued", "running"):
            return status
        assert time.monotonic() < end, status
        time.sleep(.015)


def reference(text, provider=ENGINE, grain="", gate="", syllableMs=90):
    """Calculate the expected PCM independently, using only the fixture inputs."""
    samples = []
    if provider == CONTROL:
        for ch in text:
            scale = 6 + ch.encode()[-1] % 10
            samples.extend((250 - i) * scale * (1 if i % 22 < 11 else -1) for i in range(250))
            samples.extend([0] * 550)
        recipe = "atelier.taps v1 ms=50"
    else:
        color = {"": 4, COPPER: 2, BRASS: 7}[grain]
        length = {"": 8, SHORT: 3, LONG: 9}[gate]
        n = syllableMs * 16
        active = n * length // 10
        recipe = f"atelier.patter v1 ms={syllableMs} grain={grain}({color}) gate={gate}({length})"
        for ch in text:
            code = int.from_bytes(ch.encode(), "big")
            period = 46 + code % 59
            for i in range(active):
                power = (2100 + code % 1093) * min(i, active - 1 - i, 64) // 64
                samples.append(power if i % period < period * color // 10 else -power)
            samples.extend([0] * (n - active))
    return struct.pack(f"<{len(samples)}h", *samples), recipe


def check_projection(c, scope, pcm, preview=False):
    frames = len(pcm) // 2
    op = "job.observe" if preview else "observe"
    reply = c.call(op, **scope, request=dict(t=0, frames=frames, rate=16000))
    wav = base64.b64decode(reply["audio"])
    assert reply["channels"] == 1 and wav[:4] == b"RIFF"
    expected = struct.pack(f"<{frames}f", *(x / 32768 for x, in struct.iter_unpack("<h", pcm)))
    assert wav[wav.index(b"data") + 8:] == expected, (op, sha(wav), sha(expected))
    return sha(wav)


def check_saved(c, scope, out, report, name, pcm, provider, recipe, created=None):
    segment = c.call("read", **scope)["value"]["segments"][0]
    assert segment["provider"] == provider and segment["recipe"] == recipe, segment
    if created is not None:
        assert [segment["asset"]] == created
    path = out / (name + ".wav")
    c.call("asset.export", space=scope["space"], id=segment["asset"], path=str(path))
    with wave.open(str(path), "rb") as wav:
        assert (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) == (16000, 1, 2)
        assert wav.readframes(wav.getnframes()) == pcm
    projection = check_projection(c, scope, pcm)
    report["samples"][name] = dict(frames=len(pcm) // 2, pcm=sha(pcm), projection=projection)


def desktop(out, target, steps, dark=False):
    script = ";".join(["resize:1140x840", f"id:composition/{target}", "id:tab/inspector", *steps])
    return [STUDIO, "--studio", "--silent", "--environment", TITLE,
            *(["--nanoui-dark"] if dark else []),
            "--nanoui-snapshot=" + str(out / "capture.png"), "--nanoui-script=" + script]


def gui(out, home, target, revision):
    prefix = "argument/synthesize/"
    def select(key, value):
        return [f"id:{prefix}field/{key}", f"id:{prefix}option/{key}/{value.replace('/', '%2F')}"]

    handoff = Pause(out, timeout=45)
    steps = [
        "resize:840x600", "id:action/synthesize",
        *select("provider", ENGINE),
        "id:" + prefix + "field/options/grain", "targets:" + str(out / "grains.json"),
        f"id:{prefix}option/options/grain/atelier.copper%2Freed",
        *select("options/gate", LONG),
        *select("provider", CONTROL), "targets:" + str(out / "control.json"),
        *select("provider", ENGINE), "targets:" + str(out / "reset.json"),
        *select("options/grain", BRASS), *select("options/gate", SHORT),
        "targets:" + str(out / "options.json"), "snap:" + str(out / "options.png"),
        "id:submit/synthesize", "id:tab/tasks", handoff.step, "click:采纳",
    ]
    with subprocess.Popen(desktop(out, target, steps), env=dict(os.environ, CUTRANS_HOME=str(home)),
                          stdout=subprocess.PIPE, text=True) as process:
        handoff.wait(process)
        try:
            with Client(HOST, home=home, mode="attach") as c:
                space = c.call("open", environment=TITLE)["space"]
                [job] = [j for j in c.call("job.list", space=space)["jobs"] if j["name"] == "synthesize"]
                query = dict(space=space, job=job["job"])
                assert wait_job(c, query)["status"] == "ready"
                assert c.call("read", space=space, id=target)["revision"] == revision
                check_projection(c, query, reference(TEXT, grain=BRASS, gate=SHORT)[0], preview=True)
        finally:
            handoff.resume()
        output, _ = process.communicate(timeout=45)
        assert process.returncode == 0, output[-500:]

    def fields(key):
        rows = json.loads((out / (key + ".json")).read_bytes())
        return {r["id"][len(prefix):]: r for r in rows if r["id"].startswith(prefix)}

    for key in [COPPER, BRASS]:
        menu_id = "option/options/grain/" + key.replace("/", "%2F")
        assert key in fields("grains")[menu_id]["label"]
    assert not any("field/options/" in key for key in fields("control"))
    for key in ("grain", "gate"):
        assert fields("reset")["field/options/" + key]["value"] == "无"
    assert BRASS in fields("options")["field/options/grain"]["value"]
    assert fields("options")["field/options/gate"]["value"] == "早收"
    (PROOF / "options.png").write_bytes((out / "options.png").read_bytes())


def reopen(out, home, target, recipe):
    steps = ["targets:" + str(out / "again.json"), "snap:" + str(out / "again.png"),
             "id:action/synthesize", "id:argument/synthesize/field/provider",
             "targets:" + str(out / "empty.json")]
    subprocess.run(desktop(out, target, steps, True), env=dict(os.environ, CUTRANS_HOME=str(home)),
                   check=True, stdout=subprocess.PIPE, timeout=45)
    rows = json.loads((out / "again.json").read_bytes())
    assert any(r["id"].endswith("/recipe") and r["value"] == recipe for r in rows), rows
    rows = json.loads((out / "empty.json").read_bytes())
    assert not any("/option/provider/atelier." in r["id"] for r in rows)
    (PROOF / "reopened.png").write_bytes((out / "again.png").read_bytes())


with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as scratch:
    check(Path(scratch))
