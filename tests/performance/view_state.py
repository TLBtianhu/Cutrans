"""Compare named view read/write, two-layer traversal and frame delivery in an isolated release.
Run in a registered task: python3 -B tests/performance/view_state.py --release "$d"
Optional --baseline points to a measured JSON with the identical fixture and checksums.
"""
import argparse
import base64
from collections import defaultdict
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
from time import perf_counter_ns


def digest(b):
    return sha256(b).hexdigest()


def describe(ns):
    values = sorted(t / 1e6 for t in ns)
    return dict(samples=len(values), median_ms=statistics.median(values),
                p95_ms=values[math.ceil(.95 * len(values)) - 1])


def install(client, packages):
    manifest = json.loads((packages / "index.json").read_bytes())
    done = {}

    def add(name):
        if name in done:
            return
        for dep in manifest[name]["requires"]:
            add(dep)
        path = packages / (name + ".cti")
        done[name] = digest(path.read_bytes())
        assert done[name] == manifest[name]["sha256"]
        assert client.call("install", path=str(path))["name"] == name

    # Resolve the editor in this release's own catalogue. An editor may live
    # in the composition package or in a separate package targeting it.
    editor, = [name for name, spec in manifest.items()
               if all(spec["editors"].get(k) == "ct.edit" for k in ("main", "timeline"))]
    add("ct.space")
    add(editor)
    assert "ct.edit" in done
    return done, editor


def fixture(c, environment=None):
    if environment is None:
        s = c.call("blank")["space"]
    else:
        c.call("env.create", environment=environment)
        s = c.call("open", environment=environment)["space"]

    def make(plugin, name, **values):
        return c.call("create", space=s, plugin=plugin, title=name, values=values)["id"]

    def clip(tag, source, start, offset, speed):
        return {"$id": tag, "name": "片段", "source": source, "start": start,
                "in": offset, "duration": 8, "speed": speed}

    def edit(name, *clips):
        return make("ct.edit", name, duration=20,
                    tracks=[{"$id": "picture", "name": "镜头", "clips": clips}])

    leaf = make("ct.space", "移动的球", sky="solid", meshes=[
        {"$id": "orb", "name": "球体", "shape": "sphere", "color": "#36BDA2",
         "keys": [{"$id": "start", "t": 0, "x": -2}, {"$id": "end", "t": 2.5, "x": 2}]}])
    middle = edit("内层", clip("inner", leaf, 2.5, .25, .25))
    root = edit("外层", clip("first", middle, 0, 2, 2), clip("second", middle, 10, 2, 2))
    state = c.call("state", space=s)
    raw = json.dumps(state["comps"], ensure_ascii=False, sort_keys=True)
    return s, leaf, middle, root, state["revision"], digest(raw.encode())


def position(t):
    return dict(position=dict(t=t))


def read_position(reply):
    return reply["position"]["t"]


def timeline(first):
    return dict(states={"timeline": {"type": "ct.timeline/range",
                                     "value": dict(first=first, span=5.75)}})


def read_timeline(view):
    return view["states"]["timeline"]["value"]


def measure(a, b, rounds, warm, provider):
    s, leaf, middle, root, rev, data_hash = fixture(a)
    key = dict(space=s, observer="operator", viewId="main")
    origin = 12.25
    outer = "/tracks/@picture/clips/@second/source"
    inner = "/tracks/@picture/clips/@inner/source"
    a.call("view.create", **key, id=root, **position(origin), **timeline(9.014))
    other = a.call("view.create", **dict(key, viewId="secondary"), id=root, **position(1.5))
    metrics = defaultdict(list)
    elapsed = {}

    def timed(tag, c, name, **args):
        t0 = perf_counter_ns()
        reply = c.call(name, **args)
        elapsed[tag] = perf_counter_ns() - t0
        return reply

    def request(t):
        return dict(t=t, width=320, height=180, signal="image")

    def verify_pixels(c, target, t):
        req = request(t)
        if target == leaf:
            del req["signal"]
        data = c.call("observe", space=s, id=target, request=req, delivery=dict(encoding="rgba"))
        raw = base64.b64decode(data["rgba"], validate=True)
        assert len(raw) == 320 * 180 * 4
        assert c.call("frame.release", space=s, frame=data["frame"])["released"]
        return digest(raw)

    # Cross-check the two occurrences against the actual projected source.
    hashes = {}
    for time in (origin, origin + .5):
        sig = verify_pixels(a, root, time)
        assert sig == verify_pixels(a, root, time - 10)
        assert sig == verify_pixels(a, leaf, 1.25 + (time - origin) / 2)
        hashes[str(time)] = sig
    assert len(set(hashes.values())) == 2

    # The first stream reuses 16 timestamps. The second never repeats one.
    for i in range(-warm, rounds):
        elapsed.clear()
        first = 9.014 + (i % 2) / 8
        state = timed("attach", b, "view.attach", **key)
        assert state["id"] == root and state["connections"] == 2
        moved = timed("position_write", b, "view.update", **key,
                      generation=state["generation"], **position(origin))
        assert read_position(moved) == origin
        changed = timed("range_write", a, "view.update", **key,
                        generation=moved["generation"], **timeline(first))
        read = timed("read_attached", b, "view.attach", **key)
        assert read["generation"] == changed["generation"]
        assert read_timeline(read) == dict(first=first, span=5.75)

        # Both editors consume the same timeline instance. The timer includes
        # the full MCP round trip, with assertions kept out of the sample.
        for actor, editor in ((a, "main"), (b, "timeline")):
            current = timed("bind_" + editor, actor, "view", **key, id=root, editor=provider + "/" + editor)
            assert current["settings"]["range"] == read_timeline(read), current

        # Time one multi-request operation as a whole before inspecting the outputs.
        start = perf_counter_ns()
        x = a.call("nav.enter", **key, id=root, path=outer, request=position(origin))
        y = b.call("nav.enter", **key, id=middle, path=inner)
        z = a.call("nav.back", **key, request=dict(sync=True, **position(1.5)))
        w = b.call("nav.back", **key, request=dict(sync=True))
        elapsed["two_down_two_sync_back"] = perf_counter_ns() - start
        expected = [(middle, 6.5, 1), (leaf, 1.25, 2), (middle, 7.5, 1), (root, 12.75, 0)]
        assert [(r["id"], read_position(r), r["depth"]) for r in (x, y, z, w)] == expected, (x, y, z, w)
        req = request(origin + (i % 16) / 32)
        reply = timed("observe_no_codec", a, "observe", **key, id=root, request=req,
                      delivery=dict(encoding="none"))
        assert reply["frame"] and reply["width"] == 320 and reply["height"] == 180
        assert reply["request"]["t"] == req["t"] and reply["revision"] == rev
        again = timed("frame_get_no_codec", b, "frame.get", space=s, frame=reply["frame"],
                      delivery=dict(encoding="none"))
        assert again["sourceId"] == reply["sourceId"]
        fresh_req = request(origin + .75 + (i + warm) * .25 / (rounds + warm))
        fresh = timed("observe_distinct_time", a, "observe", **key, id=root, request=fresh_req,
                      delivery=dict(encoding="none"))
        assert fresh["frame"] and fresh["request"]["t"] == fresh_req["t"]
        assert fresh["revision"] == rev and fresh["width"] == 320 and fresh["height"] == 180
        after = a.call("view.attach", **key)
        assert read_timeline(after) == read_timeline(read) and read_position(after) == 12.75
        for r in (reply, again, fresh):
            assert b.call("frame.release", space=s, frame=r["frame"])["released"]
        timed("detach", b, "view.detach", **key)
        if i >= 0:
            for label, value in elapsed.items():
                metrics[label].append(value)
    assert a.call("view.attach", **dict(key, viewId="secondary")) == other
    final = a.call("state", space=s)
    assert final["revision"] == rev
    assert digest(json.dumps(final["comps"], ensure_ascii=False, sort_keys=True).encode()) == data_hash
    assert a.call("nav.state", **key)["depth"] == 0
    assert a.call("frame.stats", space=s)["frames"] == 0
    assert verify_pixels(a, root, read_position(after)) == hashes["12.75"]
    hashes["lastDistinct"] = verify_pixels(a, root, fresh_req["t"])
    # Repeating the same traversal must not append a fresh copy of each
    # ancestor on every synchronous return.
    inventory = a.call("view.entries", **key)
    retained = [item["target"] for item in inventory["entries"]]
    assert sorted(retained) == sorted((root, middle, leaf)), retained
    assert a.call("view.read", **key)["document"]["target"] == root
    return dict(rounds=rounds, warmup=warm, revision=rev, contents=data_hash, pixels=hashes,
                retainedTargets=retained,
                scope="two MCP stdio clients attached to one signed server; 320x180; no codec",
                results={name: describe(rows) for name, rows in metrics.items()})


def prepare(release, temp):
    frozen = json.loads((release / "frozen.json").read_bytes())
    host, = release.glob("*.app/Contents/MacOS/cutrans-headless")
    sdk = release / "SDK"
    assert digest(host.read_bytes()) == frozen["headless"]
    assert digest((sdk / "client.py").read_bytes()) == frozen["sdk"]["client.py"]
    return profile_setup(host, sdk, release / "Plugins", temp, frozen["version"])


def profile_setup(host, sdk, packages, temp, version, runtime=None):
    sys.path.insert(0, str(sdk))
    from client import Client, install_services
    profile = temp / "profile"
    env = dict(os.environ, HOME=str(temp), TMPDIR=str(temp) + "/", CFFIXED_USER_HOME=str(temp),
               CUTRANS_HOME=str(profile), CUTRANS_PROVIDERS="{}")
    env.pop("CUTRANS_RUNTIME", None)
    if runtime is not None:
        env["CUTRANS_RUNTIME"] = str(runtime)
    install_services(host, profile, packages, env=env)

    def connect(mode="attach"):
        client = Client(host, home=profile, mode=mode)
        client.env = env
        return client

    with connect("isolated") as setup:
        used, editor = install(setup, packages)
    info = dict(version=version, host=digest(host.read_bytes()), packages=used, editor=editor)
    return host, env, connect, info


def run(release, rounds, warmup, temp):
    host, env, connect, info = prepare(release, temp)
    with subprocess.Popen([host, "serve"], env=env, cwd=temp, text=True,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as owner:
        try:
            owner.stdin.write('{"op":"service.list","args":{}}\n')
            owner.stdin.flush()
            assert json.loads(owner.stdout.readline())["services"]
            with connect() as a, connect() as b:
                report = measure(a, b, rounds, warmup, info["editor"])
        finally:
            owner.stdin.close()
            owner.wait(timeout=15)
    assert owner.returncode == 0
    report.update(info)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", required=True, type=Path)
    parser.add_argument("--rounds", type=int, default=200)
    parser.add_argument("--warmup", type=int, default=20)
    parser.add_argument("--baseline", type=Path)
    args = parser.parse_args()
    if args.rounds < 1 or args.warmup < 0:
        parser.error("rounds must be positive and warmup nonnegative")
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        report = run(args.release.resolve(), args.rounds, args.warmup, Path(tmp))
    if args.baseline:
        old = json.loads(args.baseline.read_bytes())
        for key in ("contents", "pixels", "scope", "rounds", "warmup", "revision"):
            assert report[key] == old[key], (key, report[key], old[key])
        report["change_pct"] = {
            k: {m: round((values[m] / old["results"][k][m] - 1) * 100, 2)
                for m in ("median_ms", "p95_ms")} for k, values in report["results"].items()}
        report["baseline"] = old["version"]
    text = json.dumps(report, ensure_ascii=False, indent=2)
    print(text)
    (Path(os.environ["CUTRANS_PROOF_DIR"]) / "states.json").write_text(text + "\n")


if __name__ == "__main__":
    main()
