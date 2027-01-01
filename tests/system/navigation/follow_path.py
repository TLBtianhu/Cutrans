"""Probe current host source against an ABI 49 fixture and its frozen plugins.

Run inside tools/dev_task.py run. The supplied release creates the test
environment only. The probe links the same session sources as the desktop.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import navigation_matrix as matrix
import navigation_concurrency as slow
from service_fixture import prepare_services

ROOT = matrix.ROOT
sys.path.insert(0, str(ROOT / "tools"))
from freeze import app, compiler, embedded, headless, release, save, sha


def cases(ids):
    sound, mix, wave = (ids[k] for k in ("sound", "mix", "wave"))
    cut, nested, scene = (ids[k] for k in ("cut3", "nested", "scene"))

    def walk(name, source, probes, *, cursor="t", connected=True, **extra):
        chain = matrix.SCENES[source]
        steps = [dict(id=ids[key], path=path,
                      request=dict(position=dict(t=t, signal="audio" if source == "audio" else "image")))
                 for key, path, t in chain[:-1]]
        if not connected:
            steps[0]["request"]["openOnly"] = True
        return dict(view=name, steps=steps, leaf=ids[chain[-1][0]], probes=probes,
                    cursor=cursor, connected=connected, **extra)

    yield walk("audio", "audio", [(sound, wave, 12.25, .5), (wave, sound, 1, 12.5),
                                  (mix, wave, 7, 1), (wave, mix, 1, 7),
                                  (sound, wave, 11.75, "NoLocation"), (cut, wave, 12.25, "NoLocation")])
    yield walk("open-only", "space", [(cut, scene, 12.25, "NoLocation")], connected=False)
    yield walk("missing-cursor", "space", [(cut, scene, 12.25, "NoLocation")], cursor="distance")
    first = walk("first", "space", [(cut, scene, 2.25, 1.25), (scene, cut, 1.5, 2.75),
                                    (cut, scene, 12.25, "NoLocation")])
    first["steps"][0].update(path=matrix.FIRST, request=dict(position=dict(t=2.25, signal="image")))
    yield first
    star, sky = ids["star"], ids["sky"]
    for branch, choice, probes in [
        ("core", 0, [(star, sky, 2, 1.5), (sky, star, 1.5, 2)]),
        ("steps", 1, [(star, sky, 2.5, 2.25), (sky, star, 1.25, 1.75),
                      (sky, star, 2.25, "AmbiguousLocation")]),
        ("tide", 2, [(star, sky, 2.5, .625), (sky, star, .625, "AmbiguousLocation")]),
    ]:
        yield dict(view=branch, steps=[dict(id=star, path="/source",
                                            request=dict(position=dict(t=1.75, signal="image"), choice=choice))],
                   leaf=sky, probes=probes, cursor="t", connected=True)
    yield walk("second", "space", [(cut, scene, 12.25, 1.25), (scene, cut, 1.5, 12.75),
                                   (cut, scene, 2.25, "NoLocation"), (scene, nested, 1.25, 6.5),
                                   (cut, scene, 18, "NoLocation")],
               retarget=[dict(op="replace", path=matrix.OUTER, value=ids["video"])])
    yield dict(view="concurrent", steps=[dict(id=ids[k], path="/source", request=dict(position=dict(t=1)))
                                         for k in ("slow-root", "slow-middle")],
               leaf=ids["slow-leaf"], probes=[], cursor="t", connected=True,
               during=[dict(path="/entries/@item/level", value=2), dict(path="/offset", value=4),
                       dict(clear=True)])


def run(work, d):
    sys.path.insert(0, str(d / "SDK"))
    from client import Client

    exe = work / "follow-path"
    subprocess.run(["zig", "build-exe", "--dep", "session", "-Mroot=tests/system/navigation/follow_path.zig",
                    "-lc", "-framework", "AudioToolbox", "-Msession=src/host/session.zig",
                    f"-femit-bin={exe}"], cwd=ROOT, check=True)
    host, runtime = d / app / headless, d / embedded / compiler
    env = dict(os.environ, HOME=str(work), TMPDIR=str(work) + "/", CFFIXED_USER_HOME=str(work),
               CUTRANS_HOME=str(work / "home"), CUTRANS_RUNTIME=str(runtime))
    prepare_services(host, work / "home", env=env)
    package = work / "orbit.iris.cti"
    subprocess.run([sys.executable, "-B", d / "SDK/pack.py", ROOT / "examples/time_mapping/orbit", package,
                    "--lib", d / "SDK/deps/ct.media"], env=env, cwd=work, check=True)
    client = Client(host, home=work / "home", mode="isolated")
    client.env = env
    with client as c:
        matrix.install(c, d / "Plugins")
        c.call("install", path=str(package))
        space, ids = matrix.build(c, work)
        for label in ("sky", "star"):
            values = {} if label == "sky" else {"source": ids["sky"]}
            ids[label] = c.call("create", space=space, plugin="orbit.iris", title=label, values=values)["id"]
        slow.install(d / "SDK", c, work)
        source = 0
        for label in ("slow-leaf", "slow-middle", "slow-root"):
            values = dict(entries=[{"$id": "item", "level": 0}], offset=1, source=source)
            source = c.call("create", space=space, plugin=slow.PACKAGE, title=label, values=values)["id"]
            ids[label] = source
        c.call("env.flush", space=space)
    tests = list(cases(ids))
    results = json.loads(subprocess.check_output([exe, matrix.ENV, json.dumps(tests)], cwd=work, env=env, timeout=60))
    assert results["second"]["route"] == results["missing-cursor"]["route"]
    assert results["first"]["route"] != results["second"]["route"]
    assert len({results[k]["route"] for k in ("core", "steps", "tide")}) == 3
    report = dict(driver=sha(exe), runtime=sha(runtime), fixtures=d.name, ids=ids, cases=tests, results=results)
    save(Path(os.environ["CUTRANS_PROOF_DIR"]) / "follow-path.json", report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, default=release)
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        run(Path(tmp), parser.parse_args().release.resolve())
