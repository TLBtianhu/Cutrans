"""Compare two signed builds against the unmodified factory fixtures, then pin row keys."""
import argparse
import hashlib
from importlib import util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from packages.factory_matrix import COMPOSITIONS, sample_values, observation

TARGETS = ("ct.score.sheet", "ct.puppet", "ct.score.tracks")
FIELDS = ("request", "transport", "format", "image", "audio", "channels", "latency", "bytes", "value", "summary")


def pin_keys(schema, value, path="row"):
    if schema["type"] == "object":
        for name, field in schema["fields"].items():
            if name in value:
                pin_keys(field, value[name], path+"_"+name)
    if schema["type"] == "array":
        for i, row in enumerate(value):
            key = path+str(i)
            if schema.get("identity"):
                row.setdefault("$id", key)
            pin_keys(schema["items"], row, key)


def compare(a, b, path=""):
    if type(a) is type(b) and isinstance(a, dict):
        assert set(a) == set(b), (path, set(a)^set(b))
        return sum((compare(a[k], b[k], path+"/"+k) for k in a), [])
    if type(a) is type(b) and isinstance(a, list):
        assert len(a) == len(b), path
        return sum((compare(x, y, path+"/"+str(i)) for i, (x, y) in enumerate(zip(a, b))), [])
    return [] if a == b else [[path, a, b]]


def run(root, release):
    root.mkdir()
    host = release/"Cutrans 0.49.app/Contents/MacOS/cutrans-headless"
    subprocess.run(["codesign", "--verify", host], check=True)
    module = util.spec_from_file_location("client", release / "SDK/client.py")
    client = util.module_from_spec(module)
    module.loader.exec_module(client)
    src = release/"Plugins"
    profile = root / "profile"
    env = dict(os.environ, HOME=str(root), TMPDIR=str(root)+"/", CFFIXED_USER_HOME=str(root), CUTRANS_HOME=str(profile))
    env.pop("CUTRANS_RUNTIME", None)
    client.install_services(host, profile, src, env=env, services=["mcp"])
    c = client.Client(host, home=profile, mode="isolated")
    c.env = env
    result = dict(host=hashlib.sha256(host.read_bytes()).hexdigest())
    with c:
        for name in json.loads((src/"index.json").read_bytes()):
            if name != "ct.mcp":
                c.call("install", path=str(src/(name+".cti")))
        specs = {i["name"]:i for i in c.call("plugins")["plugins"]}
        ordered = ["ct.tts", "ct.tracks", "ct.decode", "ct.canvas", "ct.puppet", "ct.score.sheet", "ct.score", "ct.canvas.image"]
        ordered.extend(sorted(n for n, spec in specs.items() if "schema" in spec and n not in ordered))
        for mode in ("auto", "pinned"):
            c.call("env.create", environment=mode)
            s = c.call("open", environment=mode)["space"]
            ids = {}
            for name in ordered:
                values = sample_values(name, ids)
                if mode == "pinned" and name in (*TARGETS, "ct.canvas"):
                    pin_keys(specs[name]["schema"], values)
                ids[name] = c.call("create", space=s, plugin=name, values=values)["id"]
            assert len(ids) == COMPOSITIONS
            result[mode] = {}
            for name in TARGETS:
                target = dict(space=s, id=ids[name])
                frame = c.call("observe", **target)
                spec = specs[name]
                obs = observation(frame, name, ids[name], COMPOSITIONS, spec["projection"])
                row = dict(id=ids[name], input=c.call("read", **target)["value"],
                           payload={k:frame[k] for k in FIELDS if k in frame}, hash=obs["sha256"])
                if "player" in spec:
                    played = c.call("observe", player=name, **target)
                    row["player"] = observation(played, name, ids[name], COMPOSITIONS, spec["projection"])["sha256"]
                result[mode][name] = row
            c.call("close", space=s)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("release", nargs=2, type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as d:
        a, b = (run(Path(d) / str(i), path.resolve()) for i, path in enumerate(args.release))
    report = dict(hosts=[a["host"], b["host"]], fixtures=COMPOSITIONS)
    for name in TARGETS:
        auto = compare(a["auto"][name], b["auto"][name])
        pinned = compare(a["pinned"][name], b["pinned"][name])
        print(name, str(auto)[:900], str(pinned)[:400])
        report[name] = dict(autoDifferences=auto, pinnedDifferences=pinned,
                            pinnedHash=a["pinned"][name]["hash"], playerHash=a["pinned"][name].get("player"))
    (Path(os.environ["CUTRANS_PROOF_DIR"])/"values.json").write_text(json.dumps(report, indent=2, ensure_ascii=False))
    for name in TARGETS:
        assert not report[name]["pinnedDifferences"]
        keys = [x[1:] for x in report[name]["autoDifferences"] if x[0].startswith("/input/") and x[0].endswith("/$id")]
        assert all(path == '/hash' or (path.endswith('/$id') and [x, y] in keys)
                   for path, x, y in report[name]['autoDifferences'])


if __name__ == "__main__":
    main()
