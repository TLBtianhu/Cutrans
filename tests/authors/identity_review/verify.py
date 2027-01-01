"""Exercise a non-media pipeline using the frozen SDK, services and signed app."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
LABEL = "织带裁配"
PACKAGES = ("braid.format", "braid.stock", "braid.trim", "braid.cut")
ROWS = [
    {"$id": "east", "pattern": "靛青", "width": 15, "length": 811},
    {"$id": "west", "pattern": "靛青", "width": 20, "length": 1345},
    {"$id": "plain", "pattern": "无", "width": 15, "length": 12},
    {"$id": "literal", "pattern": "靛青 · @east", "width": 15, "length": 99},
]
REORDERED = [ROWS[1], ROWS[0], *ROWS[2:]]
EAST = {"roll": "east", "usableMm": 776, "pieces": 7, "scrapMm": 76}
WEST = {"roll": "west", "usableMm": 1310, "pieces": 13, "scrapMm": 10}


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def dump(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def load(path):
    return json.loads(path.read_bytes())


def verify_sources():
    def hashes(name):
        return {path: digest for digest, path in (row.split() for row in (HERE / name).read_text().splitlines())}
    draft, manifests = hashes("FIRST_DRAFT.sha256"), hashes("manifests.sha256")
    assert set(manifests) == {name + "/plugin.json" for name in PACKAGES}
    assert set(draft) == set(manifests) | {name + "/plugin.zig" for name in PACKAGES if name != "braid.format"}
    current = {path: sha(HERE / path) for path in draft}
    assert current == {**draft, **manifests}, current
    return dict(draft=draft, current=current)


def build(sdk, tmp):
    for name in PACKAGES:
        args = [sys.executable, "-B", sdk / "pack.py", HERE / name, tmp / (name + ".cti")]
        if name != "braid.format":
            args.extend(["--lib", tmp / "braid.format.cti"])
        subprocess.run(args, cwd=tmp, check=True)


def open_space(c):
    return c.call("open", environment=LABEL)["space"]


def save(c, s):
    c.call("env.flush", space=s)
    status = c.call("env.status", space=s)
    assert not status["pending"] and not status["error"]
    assert status["revision"] == status["savedRevision"]
    c.call("close", space=s)
    return status["revision"]


def setup(c, tmp):
    for name in PACKAGES:
        receipt = c.call("install", path=str(tmp / (name + ".cti")))
        assert receipt["name"] == name
    c.call("env.create", environment=LABEL)
    s = open_space(c)
    stock = c.call("create", space=s, plugin="braid.stock", title="批次", values={"stock": ROWS})["id"]
    alt = c.call("create", space=s, plugin="braid.stock", title="批次",
                 values={"stock": [dict(row, length=row["length"] + 600) for row in REORDERED]})["id"]
    edge = c.call("create", space=s, plugin="braid.trim", title="去毛边",
                  values={"input": stock, "loss": 20})["id"]
    trim = c.call("create", space=s, plugin="braid.trim", title="除卷印",
                  values={"input": edge, "loss": 15})["id"]
    order = c.call("create", space=s, plugin="braid.cut",
                   values={"input": trim, "roll": "east", "piece": 100})["id"]
    ids = dict(stock=stock, alt=alt, edge=edge, trim=trim, order=order)
    return s, ids


def run(release, tmp, proof):
    sdk = release / "SDK"
    sys.path.insert(0, str(sdk))
    from client import Client, install_services
    home = tmp / "profile"
    os.environ.update(TMPDIR=str(tmp), CUTRANS_HOME=str(home))
    os.environ.pop("CUTRANS_RUNTIME", None)
    os.environ.pop("CUTRANS_PROVIDERS", None)
    sources = verify_sources()
    build(sdk, tmp)
    app = release / "Cutrans 0.49.app"
    host = app / "Contents/MacOS/cutrans-headless"
    desk = host.with_name("cutrans")
    subprocess.run(["codesign", "--verify", "--strict", app], check=True, cwd=tmp)
    services = install_services(host, home, release / "Plugins", services=["gui", "mcp"])
    report = {"services": services, "signedApp": app.name, "initialOrder": EAST, "firstDraft": sha(HERE / "FIRST_DRAFT.sha256"),
              "sources": sources, "cti": {name: sha(tmp / (name + ".cti")) for name in PACKAGES}}
    with Client(host, home=home, mode="isolated") as c:
        s, ids = setup(c, tmp)
        report["ids"] = ids
        data = report["initial"] = inspect(c, s, ids, ROWS, EAST)
        reply = c.call("capabilities", space=s, id=ids["stock"])
        processor = next(p for p in reply["consumers"] if p["plugin"] == "braid.trim")
        assert processor["insertable"] and processor["forwards"] == ["rolls"]
        report["initialRevision"] = save(c, s)
    report["desktop"] = desktop(desk, tmp, proof, ids, data, report["initialRevision"])
    with Client(host, home=home, mode="isolated") as c:
        s = open_space(c)
        assert inspect(c, s, ids, REORDERED, WEST) == report["desktop"]["reordered"]
        report["change"] = change(c, s, ids)
        report["copy"] = copy_chain(c, s, ids)
        revision = save(c, s)
    report["offline"] = offline(host, home, ids, revision, report["copy"])
    dump(proof / "result.json", report)
    print("检验完成", proof / "result.json")


def order_value(c, s, ids):
    return c.call("observe", space=s, id=ids["order"])["value"]


def inspect(c, s, ids, rows, expected):
    opts = c.call("candidates", space=s, id=ids["order"], path="/roll")
    assert opts["scope"] == f"#{ids['trim']}/rolls" and opts["kind"] == "member"
    labels = {"": "无", "east": "靛青 · @east", "west": "靛青 · @west",
              "plain": "无 · @plain", "literal": "靛青 · @east · @literal"}
    assert opts["items"] == [dict(value=k, label=labels[k]) for k in ["", *(r["$id"] for r in rows)]]
    public = [{"$id": r["$id"], "name": r["pattern"], "widthMm": r["width"]} for r in rows]
    for name, loss in [("stock", 0), ("edge", 20), ("trim", 35)]:
        assert c.call("catalog", space=s, id=ids[name], collection="rolls")["items"] == public
        lengths = c.call("observe", space=s, id=ids[name])["value"]
        assert lengths == [{"$id": r["$id"], "mm": max(0, r["length"]-loss)} for r in rows]
    chosen = c.call("observe", space=s, id=ids["trim"], request={"keys": ["plain", "west"]})
    assert chosen["value"] == [{"$id": "west", "mm": 1310}, {"$id": "plain", "mm": 0}]
    selected = c.call("read", space=s, id=ids["order"], path="/roll")
    assert selected["value"] == expected["roll"]
    assert order_value(c, s, ids) == expected
    return opts["items"]


def options(path, ids, selected):
    rows = load(path)
    prefix = f"option/roll:#{ids['trim']}/rolls/"
    opts = [row for row in rows if row["id"].startswith(prefix)]
    assert all(row["available"] for row in opts)
    assert [row["id"] for row in opts if row["selected"]] == [prefix + selected], opts
    label = next(row["value"] for row in rows if row["id"] == "field/roll")
    assert label == next(row["label"] for row in opts if row["selected"])
    return [dict(value=row["id"][len(prefix):], label=row["label"]) for row in opts]


def desktop(desk, tmp, proof, ids, original, rev):
    from automation import Pause
    from client import Client
    gate = Pause(tmp, timeout=45)
    select = f"id:option/roll:#{ids['trim']}/rolls/west"
    start = ["resize:840x600", f"id:composition/{ids['order']}", "id:tab/inspector", "id:field/roll"]
    steps = [*start, f"targets:{tmp}/initial.json", f"snap:{proof}/light.png",
             "id:filter/roll", "type:west", f"targets:{tmp}/search.json", select,
             gate.step, "id:field/roll", f"targets:{tmp}/open.json"]
    args = [desk, "--studio", "--silent", "--environment", LABEL]
    command = [*args, f"--nanoui-snapshot={tmp}/open.png", "--nanoui-script=" + ";".join(steps)]
    with subprocess.Popen(command, cwd=tmp, text=True, stdout=subprocess.PIPE) as process:
        try:
            gate.wait(process)
            try:
                with Client(desk.with_name("cutrans-headless"), mode="attach") as c:
                    s, = [x["space"] for x in c.call("env.list")["spaces"] if x["environment"] == LABEL]
                    assert inspect(c, s, ids, ROWS, WEST) == original
                    baseline = c.call("read", space=s, id=ids["stock"], path="/stock")
                    assert baseline["revision"] == rev + 1 and baseline["value"] == ROWS
                    c.call("patch", space=s, id=ids["stock"], revision=baseline["revision"],
                           patches=[replace("/stock", REORDERED)])
                    reordered = inspect(c, s, ids, REORDERED, WEST)
                    assert c.call("env.flush", space=s)["savedRevision"] == rev + 2
            finally:
                gate.resume()
            stdout, _ = process.communicate(timeout=60)
        except BaseException:
            if process.poll() is None:
                process.terminate()
            raise
    assert process.returncode == 0
    assert options(tmp / "initial.json", ids, "east") == original
    filtered = [r["label"] for r in load(tmp / "search.json") if r["id"].startswith("option/roll:")]
    assert filtered == ["靛青 · @west"]
    assert options(tmp / "open.json", ids, "west") == reordered
    light = json.loads(stdout)
    assert light["revision"] == rev + 2 and light["id"] == ids["order"]
    dark = subprocess.run([*args, "--nanoui-dark", f"--nanoui-snapshot={proof}/dark.png",
                           "--nanoui-script=" + ";".join([*start, f"targets:{tmp}/dark.json"])],
                          cwd=tmp, check=True, timeout=60, text=True, stdout=subprocess.PIPE)
    assert options(tmp / "dark.json", ids, "west") == reordered
    settled = json.loads(dark.stdout)
    assert settled["revision"] == rev + 2 and settled["id"] == ids["order"]
    draft = json.dumps({"input": ids["trim"], "piece": 100, "roll": "missing"})
    bad = [*start[:2], "id:tab/cut", "id:cut/text", "chord:cmd+a", "type:" + draft, "id:cut/commit", f"targets:{tmp}/cut.json"]
    failure = subprocess.run([*args, f"--nanoui-snapshot={proof}/cut.png",
                              "--nanoui-script=" + ";".join(bad)],
                             cwd=tmp, check=True, timeout=60, text=True, stdout=subprocess.PIPE)
    result = json.loads(failure.stdout)
    targets = load(tmp / "cut.json")
    assert next(r["value"] for r in targets if r["id"] == "cut/text") == draft
    assert result["localEdits"]["drafts"] == 1
    assert result["revision"] == rev + 2
    return dict(search=filtered, selected=WEST, reordered=reordered, revision=light["revision"],
                cut=dict(draft=json.loads(draft), revision=result["revision"], message=result["message"],
                         diagnosticTargets=[r["id"] for r in targets if "missing" in r["label"]]))


def replace(path, value):
    return dict(op="replace", path=path, value=value)


def reject(c, error, op, **args):
    from client import ToolError
    try:
        c.call(op, **args)
    except ToolError as exc:
        assert exc.payload["err"] == error, exc.payload
        return exc.payload["message"]
    raise AssertionError(f"{op} failed to reject {error}")


def change(c, s, ids):
    catalogs = [c.call("catalog", space=s, id=ids[k], collection="rolls")["items"] for k in ("stock", "alt")]
    assert catalogs[0] == catalogs[1]
    impact = c.call("impact", space=s, id=ids["edge"], path="/input")
    assert impact["affected"] == [dict(id=ids["order"], path="/roll", value="west",
                                       collection="rolls", source=ids["trim"])]
    args = dict(space=s, revision=impact["revision"])
    # Force both a new publishing composition and a different physical length.
    plan = [{"op": "copy", "from": ids["alt"], "as": "batch"},
            {"op": "rebind", "id": ids["edge"], "path": "/input", "to": "batch", "from": ids["stock"]},
            dict(op="patch", id=ids["edge"], patches=[replace("/loss", 23)])]
    denied = reject(c, "RebindRequired", "transaction", **args, steps=plan)
    assert "/roll" in denied
    plan.append(dict(op="patch", id=ids["order"], patches=[replace("/roll", "west")]))
    trial = c.call("transaction", **args, steps=plan, preview=True, target=ids["order"],
                   request={}, stats=True, includeBefore=True)
    after = trial["sample"]
    comparison = after["comparison"]
    before = comparison["original"]
    assert before["value"] == WEST
    assert after["value"] == dict(roll="west", usableMm=1907, pieces=19, scrapMm=7)
    assert before["request"] == after["request"] == {}
    assert before["id"] == after["id"] == ids["order"]
    assert before["revision"] == after["revision"] == args["revision"]
    assert comparison["changed"] and comparison["before"] != comparison["after"]
    paths = []
    for sample, source in [(before, ids["stock"]), (after, trial["ids"]["batch"])]:
        steps = sorted(sample["stats"]["samples"], key=lambda row: -row["depth"])
        path = [step["id"] for step in steps]
        assert path == [source, ids["edge"], ids["trim"], ids["order"]]
        assert all(step["request"] == {"keys": ["west"]} for step in steps[:-1])
        paths.append(path)
    assert order_value(c, s, ids) == WEST
    assert c.call("env.status", space=s)["revision"] == args["revision"]
    done = c.call("transaction", **args, steps=plan)
    assert done["ids"] == trial["ids"] == {"batch": max(ids.values()) + 1}
    assert done["revision"] == args["revision"] + 1
    assert order_value(c, s, ids) == after["value"]
    conflict = reject(c, "Conflict", "patch", **args, id=ids["order"], patches=[replace("/roll", "east")])
    assert "/roll" in conflict
    assert order_value(c, s, ids) == after["value"]
    c.call("undo", space=s, revision=done["revision"])
    assert order_value(c, s, ids) == WEST
    assert c.call("read", space=s, id=ids["edge"])["value"] == {"input": ids["stock"], "loss": 20}
    return dict(allocated=done["ids"], stale=conflict, affected=impact["affected"], rejected=denied, paths=paths, before=before["value"],
                after=after["value"], undo=WEST, revision=done["revision"])


def copy_chain(c, s, ids):
    label = LABEL + "副本"
    c.call("env.create", environment=label)
    dst = c.call("open", environment=label)["space"]
    c.call("create", space=dst, plugin="braid.stock")
    c.call("create", space=dst, plugin="braid.stock")
    result = c.call("env.copy", **{"from": s}, space=dst, roots=[ids["order"]],
                    revision=c.call("env.status", space=dst)["revision"],
                    sourceRevision=c.call("env.status", space=s)["revision"])
    assert str(ids["alt"]) not in result["map"]
    mapped = {k: result["map"][str(i)] for k, i in ids.items() if k != "alt"}
    assert mapped["order"] != ids["order"]
    inspect(c, dst, mapped, REORDERED, WEST)
    save(c, dst)
    return mapped


def offline(host, home, ids, rev, copied):
    from client import Client
    root = home / "Environments" / LABEL
    other = home / "Environments" / (LABEL + "副本")
    table = root / "environment.json"

    def origin(path, order):
        return load(path / "environment.json")["memberOrigins"][str(order)]["/roll#west"]

    source_digest = origin(root, ids["order"])
    copied_digest = origin(other, copied["order"])
    assert source_digest != copied_digest
    with Client(host, home=home, mode="isolated") as c:
        dst = c.call("open", environment=other.name)["space"]
        assert order_value(c, dst, copied) == WEST
        save(c, dst)

    report = {}
    cuts = root / "Compositions"
    for name, field, value, error in [
        ("stock", "stock", [r for r in ROWS if r["$id"] != "west"], "DanglingMember"),
        ("edge", "input", ids["alt"], "RebindRequired"),
        ("order", "roll", "missing", "DanglingMember"),
    ]:
        path = cuts / f"{ids[name]}.cut"
        original = path.read_bytes()
        data = load(path)
        data["values"][field] = value
        dump(path, data)
        frozen = {file: sha(file) for file in [table, *cuts.glob("*.cut")]}
        with Client(host, home=home, mode="isolated") as c:
            message = reject(c, error, "open", environment=LABEL)
        print(error, message)
        assert all(sha(file) == digest for file, digest in frozen.items())
        assert f"Compositions/{ids['order']}.cut" in message and "/roll" in message
        assert f"#{ids['trim']}" in message
        assert ("missing" if name == "order" else "west") in message
        report[name] = {"err": error, "message": message}
        path.write_bytes(original)

    path = cuts / f"{ids['stock']}.cut"
    data = load(path)
    data["values"]["stock"] = [dict(r, length=1600) if r["$id"] == "west" else r for r in ROWS]
    dump(path, data)
    with Client(host, home=home, mode="isolated") as c:
        s = open_space(c)
        final = order_value(c, s, ids)
        assert final == dict(roll="west", usableMm=1565, pieces=15, scrapMm=65)
        assert save(c, s) == rev + 1
    assert origin(root, ids["order"]) == source_digest
    report["origin"] = dict(source=source_digest, copy=copied_digest)
    report["recovered"] = final
    return report


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("复验需启用 Python 断言")
    parser = argparse.ArgumentParser()
    parser.add_argument("--release", type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as work:
        run(args.release.resolve(), Path(work), Path(os.environ["CUTRANS_PROOF_DIR"]))
