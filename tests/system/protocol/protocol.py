"""Compare the published observe schema, both MCP entry points and retained frames."""
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))
from freeze import app, binary, digest, headless, release, save, sha, verify


def catalog(sdk):
    command = [sys.executable, "-B", sdk / "protocol.py"]
    subprocess.run([*command, "--check", "--zig", ROOT / "src/host/protocol.zig"], check=True)
    tools = json.loads(subprocess.check_output(command))
    entries = {item["name"]: item["inputSchema"] for item in tools}
    assert len(entries) == len(tools) == 102
    assert entries["transaction"]["required"] == ["space", "revision", "steps"]
    for operation in ("preview", "transaction"):
        assert entries[operation]["properties"]["includeBefore"]["type"] == "boolean"
        assert "includeBefore" not in entries[operation]["required"]
    prepare = entries["runtime.prepare"]
    assert set(prepare["required"]) == {"space", "id"}
    assert prepare["properties"]["request"]["type"] == "object"
    assert not prepare["additionalProperties"]
    assert entries["impact"]["required"] == entries["capabilities"]["required"] == ["space", "id"]
    assert entries["job.start"]["properties"]["output"]["type"] == "string"
    resources = entries["runtime.resources"]
    assert not resources["required"] and not resources["additionalProperties"]
    assert set(resources["properties"]) == {"instances"}
    all_rows, page = resources["properties"]["instances"]["oneOf"]
    assert all_rows["enum"] == ["all"] and not page["required"] and not page["additionalProperties"]
    assert set(page["properties"]) == {"provider", "instance", "after", "limit"}
    assert page["properties"]["limit"]["default"] == 64 and page["properties"]["limit"]["maximum"] == 256
    trim = entries["runtime.trim"]
    assert not trim["required"] and not trim["additionalProperties"] and set(trim["properties"]) == {"level", "instances"}
    assert trim["properties"]["instances"] == all_rows
    assert trim["properties"]["level"]["enum"] == ["warning", "critical"]
    assert entries["playback.start"]["properties"]["waitReady"]["default"] is True
    for operation in ("view.store", "view.bind", "view.recall", "view.forget"):
        assert set(entries[operation]["required"]) == {"space", "observer", "viewId", "entry"}
    assert set(entries["view.entries"]["required"]) == {"space", "observer", "viewId"}
    for operation in ("view.read", "view.write", "view.patch"):
        assert "entry" not in entries[operation]["required"]
        assert entries[operation]["properties"]["entry"]["minLength"] == 1
    change = entries["view.batch"]["properties"]["changes"]["items"]
    assert "entry" not in change["required"] and change["properties"]["entry"]["minLength"] == 1
    assert entries["view.save"]["properties"]["entries"]["items"]["minLength"] == 1
    for option in ("via", "unbind"):
        assert entries["view.bind"]["properties"][option]["type"] == "boolean"
    for op in ("observe", "frame.stats"):
        assert json.loads(subprocess.check_output([*command, op])) in tools
    observe = entries["observe"]
    assert set(observe["required"]) == {"space", "id"}
    fields = observe["properties"]
    assert fields["demand"]["default"] == "exact" and set(fields["demand"]["enum"]) == {"latest", "exact"}
    page_guard, target, rule = observe["allOf"]
    assert page_guard["if"] == {"required": ["valueRange"]}
    assert {tuple(x["required"]) for x in page_guard["then"]["not"]["anyOf"]} == {
        ("delivery",), ("targetQuery",), ("editor",), ("preview",)}
    assert entries["value.read"]["required"] == entries["value.release"]["required"] == ["space","result"]
    assert fields["valueRange"] == entries["value.read"]["properties"]["valueRange"]
    limit = fields["valueRange"]["properties"]["limit"]
    assert (limit["minimum"], limit["default"], limit["maximum"]) == (4, 16384, 65536)
    assert target["if"] == {"required": ["demandTarget"]}
    assert target["then"] == {"required": ["demand"], "properties": {"demand": {"const": "latest"}}}
    assert fields["demandTarget"]["minLength"] == 1 and fields["demandTarget"]["maxLength"] == 128
    assert rule["if"] == {"required": ["demand"], "properties": {"demand": {"const": "latest"}}}
    assert set(rule["then"]["required"]) == {"observer", "viewId"}
    for key in ("observer", "viewId"):
        assert fields[key]["type"] == "string" and rule["then"]["properties"][key]["minLength"] == 1
    assert entries["frame.stats"]["required"] == ["space"]
    query = fields["targetQuery"]
    assert query["additionalProperties"] is False
    assert query["properties"]["limit"]["default"] == 64
    assert query["properties"]["limit"]["maximum"] == 256
    assert query["properties"]["count"]["default"] is True
    assert set(query["properties"]["fields"]["items"]["enum"]) == {
        "key", "action", "x", "y", "w", "h", "label", "unit", "value"}
    assert "cursor" not in query["properties"]
    assert entries["frame.get"]["properties"]["targetQuery"] == query
    for name in ("frame.point", "frame.targets"):
        fields = entries[name]["properties"]["targetQuery"]["properties"]
        assert fields["cursor"]["type"] == "string"
        assert {k: v for k, v in fields.items() if k != "cursor"} == query["properties"]
    assert entries["frame.targets"]["required"] == ["space", "frame"]
    return tools


def probe(c, packages):
    from client import ToolError
    for package in packages:
        c.call("install", path=str(package))
    s = c.call("blank")["space"]
    n = c.call("create", space=s, plugin="demo.dial")["id"]
    rev = c.call("state", space=s)["revision"]
    # The player uses only fraction. Check the return from the linked
    # portable64 library separately, with a nontrivial conversion factor.
    percent = c.call("observe", space=s, id=n, request={"unit": "percent"})["value"]
    assert percent == {"fraction": .25, "reading": 25}, percent
    target = dict(space=s, id=n, player="demo.dial", request=dict(unit="percent", width=64, height=24))
    latest = dict(demand="latest", observer="甲", viewId="左")

    def stats():
        return c.call("frame.stats", space=s)

    def release_frame(response):
        assert c.call("frame.release", space=s, frame=response["frame"])["released"]

    invalid = [
        dict(demand="latest"), dict(demand="latest", observer="甲"), dict(demand="latest", viewId="左"),
        dict(latest, observer=""), dict(latest, viewId=""), dict(latest, observer=3),
        dict(latest, viewId=False), dict(latest, demand="other"), dict(latest, demand=1),
    ]
    rejected = []
    for args in invalid:
        try:
            c.call("observe", **target, **args)
        except ToolError as err:
            assert err.payload["err"] == "InvalidDemand" and "frame" not in err.payload, err.payload
            rejected.append(dict(args=args, error=err.payload["err"]))
        else:
            raise AssertionError(("accepted invalid demand", args))
    assert not c.call("frame.list", space=s)["frames"] and stats()["chargedBytes"] == 0

    # Invalid delivery metadata must not replace an existing interaction
    # or create a file, even if the client asks for the newest observation.
    scope = dict(space=s, observer=latest["observer"], viewId=latest["viewId"])
    editor = dict(scope, id=n, editor="demo.dial/main", request=target["request"])
    seen = c.call("observe", **editor, delivery=dict(encoding="none"))
    source = dict(space=s, frame=seen["frame"])
    without = c.call("frame.targets", **source, targetQuery=dict(limit=0))
    assert not {"targets", "targetCount", "nextTargetOffset"}.intersection(without)
    invalid_queries = [None, False, [], {"limit": -1}, {"offset": -1}, {"limit": 257},
                       {"offset": 2**53}, {"key": ""}, {"action": "a\x00b"},
                       {"limit": .5}, {"action": 3}, {"extra": True}, {"fields": []},
                       {"fields": ["other"]}, {"fields": ["key", "key"]}, {"fields": [8]},
                       {"fields": "x"}, {"count": 1}, {"count": False, "limit": 0},
                       {"cursor": "unknown"}, {"cursor":"x", "offset":0}, {"cursor":"x", "limit":0}]
    file = Path(os.environ["CUTRANS_SCRATCH_DIR"]) / "invalid-delivery.rgba"
    assert not file.exists()
    save_to = dict(encoding="file", path=str(file))
    for op, kwargs in (("observe", dict(editor, demand="latest", delivery=save_to)),
                       ("frame.get", dict(source, delivery=save_to)),
                       ("frame.point", dict(source, x=0, y=0)), ("frame.targets", source)):
        for query in invalid_queries:
            try:
                c.call(op, **kwargs, targetQuery=query)
            except ToolError as err:
                assert err.payload["err"] == "InvalidTargetQuery", err.payload
            except RuntimeError as err:
                # Embedded NUL cannot cross the plugin string boundary.
                # The MCP service rejects it before the tool can dispatch.
                assert query == {"action": "a\x00b"}
                problem, = err.args
                assert problem["code"] == -32000 and problem["message"].strip() == "service.call InvalidPluginString"
            else:
                raise AssertionError((op, query))
    assert not file.exists() and stats()["frames"] == 1
    pointer = dict(scope, observation=seen["observation"])
    assert c.call("pointer", **pointer, phase="down", x=20, y=10)["preview"]
    c.call("pointer", **pointer, phase="cancel")
    release_frame(seen)
    assert c.call("state", space=s)["revision"] == rev

    # The dial starts at 25%. A change of demand or delivery must preserve its pixels.
    left, right = bytes([22, 188, 153, 255]), bytes([33, 42, 58, 255])
    reference = (left * 16 + right * 48) * 24
    for args in ({}, dict(demand="exact")):
        r = c.call("observe", **target, **args, delivery=dict(encoding="rgba"))
        assert base64.b64decode(r["rgba"], validate=True) == reference
        release_frame(r)
    full = c.call("observe", **target, **latest, delivery=dict(encoding="none"))
    assert "image" not in full and "rgba" not in full and full["frame"]
    initial = stats()
    crop = dict(x=14, y=1, width=4, height=2)
    alias = c.call("frame.get", space=s, frame=full["frame"], delivery=dict(encoding="rgba", crop=crop))
    assert base64.b64decode(alias["rgba"], validate=True) == (left * 2 + right * 2) * 2
    shared = stats()
    assert initial["frames"] == 1 and shared["frames"] == 2
    assert initial["blocks"] == shared["blocks"] == 1
    assert initial["pixelBytes"] == shared["pixelBytes"] >= len(reference)
    frames = c.call("frame.list", space=s)["frames"]
    assert len(frames) == 2 and len({f["sourceId"] for f in frames}) == 1
    assert {f["frame"] for f in frames} == {alias["frame"], full["frame"]}
    for f in frames:
        assert not f["desktop"] and f["player"] == target["player"] and f["backend"] == "cpu", f
        assert (f["observer"], f["viewId"], f["id"], f["revision"]) == ("甲", "左", n, rev), f
        assert "t" not in f and "t" not in f["request"] and f["request"]["unit"] == "percent", f
    release_frame(full)
    restored = c.call("frame.get", space=s, frame=alias["frame"], delivery=dict(encoding="rgba"))
    assert base64.b64decode(restored["rgba"], validate=True) == reference
    for item in (alias, restored):
        release_frame(item)
    final = stats()
    assert final["frames"] == final["blocks"] == final["chargedBytes"] == 0
    assert c.call("state", space=s)["revision"] == rev
    return dict(rejected=rejected, rejectedTargetQueries=4 * len(invalid_queries),
                percent=percent, pixels=digest(reference), frames=frames, revision=rev,
                shared=shared, released=final)


def main(work):
    rec = verify()
    sdk = release / "SDK"
    sys.path.insert(0, str(sdk))
    from client import Client
    tools = catalog(sdk)
    env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/")
    env.pop("CUTRANS_RUNTIME", None)
    packages = []
    for name in ("demo.scale", "demo.dial"):
        package = work / (name + ".cti")
        cmd = [sys.executable, "-B", sdk / "pack.py", sdk / "example" / name, package]
        if name == "demo.dial":
            cmd.extend(["--lib", sdk / "example/demo.scale"])
        subprocess.run(cmd, check=True, cwd=work, env=env)
        packages.append(package)
    report = dict(host=rec["headless"], desktop=rec["binary"], sdk=rec["archive"], tools=len(tools),
                  protocol=sha(sdk / "protocol.py"), packages={p.name: sha(p) for p in packages})
    for name, program in (("headlessMcp", headless), ("desktopMcp", binary)):
        prepare_services(release / app / program, work / name, env=env)
        client = Client(release / app / program, mode="isolated")
        client.env = dict(env, CUTRANS_HOME=str(work / name))
        with client as c:
            assert c.tools() == tools
            report[name] = probe(c, packages)
    assert report["headlessMcp"]["rejected"] == report["desktopMcp"]["rejected"]
    save(Path(os.environ["CUTRANS_PROOF_DIR"]) / "protocol36.json", report)
    print("工具", len(tools), "每个 MCP 入口拒绝", len(report["headlessMcp"]["rejected"]), "种错误输入")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        main(Path(tmp))
