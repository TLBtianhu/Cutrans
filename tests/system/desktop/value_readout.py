"""Expand a value without changing the CUT, its active editor or a different view."""
import json
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from editing.cut_slow import options, save, sha
from service_fixture import prepare_services
import disk


SOURCE = r'''
const ct = @import("cutrans");
export fn ct_render(raw: *ct.CT, v: ct.Value) ct.Value {
    const c = ct.Call{.raw=raw};
    const value = c.object() orelse return null;
    const rows = c.array() orelse return null;
    const count:usize = @intFromFloat(c.number(v, "count"));
    if (!c.putText(value, "optical_viscosity_calibration_at_incident_ray_angle", "不同入射角下的材料标定读数没有遗漏，末尾为光纤。")) return null;
    if (!c.putNumber(value, "offset", -12345.6789)) return null;
    if (!c.putText(value, "label", "末字段在数组后面")) return null;
    for (0..count) |i| c.append(rows, c.num(@floatFromInt(i)));
    c.put(value, "samples", rows);
    // Ordinary fields may have the same names as encoded delivery parts.
    if (!c.putText(value, "image", "AQ==") or !c.putText(value, "audio", "Ag==")) return null;
    if (!c.putNumber(value, "lastNumber", 987654.125)) return null;
    return value;
}
'''


def ranged(c, space, item, revision, complete):
    from client import ToolError
    query = dict(space=space, id=item, revision=revision)

    def refused(operation, reason, **kwargs):
        try:
            c.call(operation, **kwargs)
        except ToolError as e:
            assert e.payload["err"] == reason, e.payload
        else:
            raise AssertionError((operation, kwargs))

    for value in [None, [], {"offset": -1}, {"limit": 3}, {"limit": 65537}, {"x": 2}]:
        refused("observe", "InvalidValueRange", **query, valueRange=value)
    for key in ["targetQuery", "delivery", "editor", "preview"]:
        refused("observe", "InvalidValueRange", **query, valueRange={}, **{key: {}})
    seen = c.call("observe", **query, stats=True, valueRange={"limit": 79})
    assert "value" not in seen and seen["stats"]["renders"] == 1
    key = dict(space=space, result=seen["result"])
    changed = c.call("patch", **query, patches=[dict(op="replace", path="/count", value=7)])
    assert changed["revision"] == revision + 1
    assert c.call("observe", space=space, id=item)["value"]["samples"] == list(range(7))
    refused("observe", "StaleRevision", **query, valueRange={})
    pages = []
    total = seen["valueRange"]["totalBytes"]
    assert total > 65536
    at = 0
    while True:
        part = seen["valueRange"]
        assert seen["revision"] == revision and seen["result"] == key["result"]
        assert part["offset"] == at and part["totalBytes"] == total and part["nextOffset"] > at
        pages.append(part["text"].encode())
        assert len(pages[-1]) <= (4093 if at else 79)
        at += len(pages[-1])
        assert at == part["nextOffset"]
        if at == total:
            break
        seen = c.call("value.read", **key, valueRange={"offset": at, "limit": 4093})
    data = b"".join(pages)
    assert json.loads(data) == complete
    for invalid in [total + 1, data.index("入".encode()) + 1]:
        refused("value.read", "InvalidValueRange", **key, valueRange={"offset": invalid})
    end = c.call("value.read", **key, valueRange={"offset": total})["valueRange"]
    assert end["text"] == "" and end["nextOffset"] == total
    suffix = c.call("value.read", **key, valueRange={"offset": total - 40})["valueRange"]
    assert suffix["text"].encode() == data[-40:]
    assert c.call("value.release", **key)["released"]
    refused("value.read", "MissingResult", **key)
    restored = c.call("undo", space=space, revision=revision + 1)
    assert c.call("observe", space=space, id=item)["value"] == complete
    return dict(totalBytes=total, pages=len(pages), sha256=hashlib.sha256(data).hexdigest(),
                revision=revision, edited=changed["revision"], restored=restored["revision"], tail=suffix["text"])


def concurrent(args, work, proof, env, environment, item, revision, total):
    from client import Client, ToolError
    from automation import Pause
    gate = Pause(work, timeout=60)
    script = ["resize:854x620", "live:0.5", "id:result/expand", "live:0.5", "id:result/last",
              "live:0.1", f"targets:{work}/old.json", gate.step, "live:0.5", "id:result/last",
              "live:0.1", f"targets:{work}/new.json"]
    command = [args.desktop, "--studio", "--silent", "--nanoui-light", "--environment", environment,
               "--id", str(item), f"--nanoui-snapshot={proof}/value-new.png", "--nanoui-script="+";".join(script)]
    process = subprocess.Popen(command, cwd=work, env=env, stdout=subprocess.PIPE, text=True)

    def connect():
        c = Client(args.host, home=env["CUTRANS_HOME"], mode="attach")
        c.env.update(env)
        return c

    try:
        gate.wait(process)
        with connect() as reader, connect() as writer:
            space, = (x["space"] for x in reader.call("env.list")["spaces"] if x["environment"] == environment)
            observed = reader.call("observe", space=space, id=item, revision=revision, observer="viewer",
                                   viewId="detail", demand="latest", valueRange={"limit": 80})
            assert observed["valueRange"]["totalBytes"] == total
            key = dict(space=space, result=observed["result"])
            for operation in ("value.read", "value.release"):
                try:
                    writer.call(operation, **key)
                except ToolError as e:
                    assert e.payload["err"] == "MissingResult", e.payload
                else:
                    raise AssertionError(operation)
            updated = writer.call("patch", space=space, id=item, revision=revision,
                                  patches=[dict(op="replace", path="/count", value=7)])
            assert updated["revision"] == revision + 1
            old = reader.call("value.read", **key, valueRange={"offset": total - 160})
            assert old["revision"] == revision and "12499" in old["valueRange"]["text"]
            assert reader.call("value.release", **key)["released"]
            # Leave a separate result to the connection's disconnect hook.
            new = reader.call("observe", space=space, id=item, valueRange={})
            assert json.loads(new["valueRange"]["text"])["samples"] == list(range(7))
        gate.resume()
        stdout, _ = process.communicate(timeout=60)
        assert process.returncode == 0
    except BaseException:
        process.kill()
        process.communicate()
        raise
    assert json.loads(stdout)["revision"] == revision + 1
    old, new = [json.loads((work / (step + ".json")).read_bytes()) for step in ("old", "new")]
    assert any(row["id"] == "result/page" for row in old)
    assert not any(row["id"] == "result/page" for row in new)
    lines = [row["value"].strip() for row in new if row["id"].startswith("result/line/")]
    assert "6" in lines and "12499" not in lines and '"lastNumber": 987654.125' in lines, lines
    return dict(oldRevision=revision, newRevision=revision + 1, crossConnectionRejected=True, lines=lines)


def check(args, work, proof):
    sys.path.insert(0, str(args.sdk))
    from client import Client, ToolError
    name = "lab.readout"
    source = work / name
    source.mkdir()
    save(source / "plugin.json", dict(abi=49, name=name, title="标定数据",
                                     projection="lab.measure", formats={"lab.measure":dict(present="value")},
                                     schema=dict(type="object", fields=dict(count=dict(
                                         type="integer", title="样本数", default=42, min=1, max=20000)))))
    (source / "plugin.zig").write_text(SOURCE)
    package = work / (name+".cti")
    subprocess.run([sys.executable, "-B", args.sdk / "pack.py", source, package],
                   check=True, cwd=work, stdout=subprocess.DEVNULL)
    home = work/"user"
    folder = home/"Environments"/"完整结果"
    env = dict(os.environ, CUTRANS_HOME=str(home), CUTRANS_RUNTIME=str(args.runtime),
               HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work)+"/")
    prepare_services(args.host, home, env=env)
    client = Client(args.host, home=home, mode="isolated")
    client.env.update(env)
    report = dict(desktop=sha(args.desktop), host=sha(args.host))
    with client as c:
        c.call("install", path=str(package))
        c.call("env.create", environment=folder.name)
        s = c.call("open", environment=folder.name)["space"]
        regular = c.call("create", space=s, plugin=name)["id"]
        large = c.call("create", space=s, plugin=name, values=dict(count=12500))["id"]
        revision = c.call("env.flush", space=s)["revision"]
        baseline = c.call("observe", space=s, id=regular)["value"]
        complete = c.call("observe", space=s, id=large)["value"]
        assert baseline["lastNumber"] == 987654.125 and baseline["samples"] == list(range(42))
        assert complete["samples"] == list(range(12500))
        plan = dict(space=s, id=regular, revision=revision, compare=True, includeBefore=True,
                    patches=[dict(op="replace", path="/count", value=41)])
        blocks = c.request("tools/call", name="preview", arguments=plan)["content"]
        assert [b["type"] for b in blocks] == ["text"], blocks
        trial = json.loads(blocks[0]["text"])
        assert trial["comparison"]["original"]["value"] == baseline
        assert trial["value"] == dict(baseline, samples=list(range(41)))
        assert (trial["value"]["image"], trial["value"]["audio"]) == ("AQ==", "Ag==")
        report["valueBlocks"] = [b["type"] for b in blocks]
        report["ranged"] = ranged(c, s, large, revision, complete)
        revision = c.call("env.flush", space=s)["revision"]
        result = c.call("observe", space=s, id=large, valueRange={})["result"]
        c.call("close", space=s)
        try:
            c.call("value.read", space=s, result=result)
        except ToolError as exc:
            assert exc.payload["err"] == "MissingResult"
        else:
            raise AssertionError("retained after close")
    original = disk.stamp(folder)
    for tag, target, studio, size in [
            ("narrow", regular, False, "310x480"), ("studio", regular, True, "854x620"),
            ("large", large, False, "310x490"), ("dark", large, True, "854x620")]:
        def capture(step):
            return [f"targets:{work}/{tag}-{step}.json", f"snap:{proof}/value-{tag}-{step}.png"]
        steps = (["id:result/next", "live:0.1", *capture("next"),
                  "id:result/previous", "live:0.1", *capture("previous")] if target == large else [])
        script = [f"resize:{size}", "live:0.5", "id:result/expand", "live:0.5", *capture("top"), *steps,
                  "id:result/last", "live:0.1", *capture("bottom"), "id:result/first", "live:0.1",
                  f"targets:{work}/{tag}-again.json", "id:result/close", "live:0.2",
                  f"targets:{work}/{tag}-closed.json"]
        cmd = [args.desktop, *(["--studio", "--silent", "--nanoui-dark"] if studio else ["--nanoui-light"]),
               "--environment", folder.name, "--id", str(target),
               f"--nanoui-snapshot={proof}/value-{tag}-closed.png", "--nanoui-script="+";".join(script)]
        state = json.loads(subprocess.check_output(cmd, cwd=work, env=env, timeout=40))
        assert state["revision"] == revision and disk.stamp(folder) == original

        def targets(step):
            return {f["id"]: f for f in json.loads((work/(tag+"-"+step+".json")).read_bytes())}

        def visible(step):
            rows = {int(k.rsplit("/", 1)[1]):v["value"] for k,v in targets(step).items()
                    if k.startswith("result/line/")}
            return "".join(rows[k] for k in sorted(rows))

        top, last = visible("top"), visible("bottom")
        assert top == visible("again"), (top,visible("again"))
        assert "optical_viscosity_calibration_at_incident_ray_angle" in top and "末尾为光纤。" in top, top
        assert "-12345.6789" in top and "samples" in top, top
        limited = "result/truncated" in targets("bottom")
        assert not limited and '"lastNumber": 987654.125' in last, last
        assert ("12499" if target == large else "41") in last, last
        if target == large:
            n = (report["ranged"]["totalBytes"] + 16383) // 16384
            assert visible("previous") == top and visible("next") != top
            for step, page in [("top", 1), ("next", 2), ("previous", 1), ("bottom", n), ("again", 1)]:
                assert targets(step)["result/page"]["value"] == f"{page}/{n}", targets(step)
        for step, action, label in (("top", "close", "收起"), ("closed", "expand", "展开")):
            button = targets(step)["result/"+action]
            assert button["label"] == label and button["rect"]["w"] >= 46, button
        assert "result/last" not in targets("closed")
        report[tag] = dict(top=top, bottom=last, limitShown=limited, revision=revision)
    report["concurrent"] = concurrent(args, work, proof, env, folder.name, large,
                                      revision, report["ranged"]["totalBytes"])
    with client as c:
        space = c.call("open", environment=folder.name)["space"]
        assert c.call("observe", space=space, id=large)["value"]["samples"] == list(range(7))
    save(proof/"value-readout.json", report)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        check(options(), Path(tmp), Path(os.environ["CUTRANS_PROOF_DIR"]))
