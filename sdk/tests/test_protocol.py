"""Regenerate a fresh host interface using only the public SDK."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


SDK = Path(__file__).resolve().parents[1]


def check(work):
    kit = work / "作者 SDK"
    host = work / "host"
    script = kit / "protocol.py"
    (kit / "docs").mkdir(parents=True)
    shutil.copyfile(SDK / "protocol.py", script)
    shutil.copytree(SDK / "validator", kit / "validator")
    for page in ("Automation.md", "Spec.md", "Mock.md"):
        shutil.copyfile(SDK / "docs" / page, kit / "docs" / page)

    def invoke(mode, rejected=None):
        command = [sys.executable, "-B", script, mode, "--zig", host / "protocol.zig"]
        result = subprocess.run(command, cwd=work, capture_output=True, text=True)
        if rejected is None:
            result.check_returncode()
        elif not result.returncode or str(rejected) not in result.stderr:
            raise AssertionError((command, rejected, result.stderr))

    # A stale generated reference must never become the host's input.
    (kit / "validator/reference.zig").write_text("stale")
    invoke("--generate")
    invoke("--check")
    signatures = {t["name"]: t["inputSchema"] for t in json.loads(
        subprocess.check_output([sys.executable, "-B", script], cwd=work))}
    assert len(signatures) == 102, len(signatures)
    assert signatures["runtime.prepare"]["required"] == ["space","id"]
    tx = signatures["transaction"]
    assert {"target","request","stats","includeBefore"} <= tx["properties"].keys()
    assert tx["required"] == ["space", "revision", "steps"]
    assert {step["properties"]["op"]["const"] for step in
            tx["properties"]["steps"]["items"]["oneOf"]} == {"create", "copy", "patch", "rebind"}
    for op in ("impact", "capabilities"):
        assert signatures[op]["required"] == ["space", "id"]
    assert signatures["job.start"]["properties"]["output"]["type"] == "string"
    assert {"target","stats","compare","includeBefore"} <= signatures["preview"]["properties"].keys()
    for name in ("runtime.resources", "runtime.trim"):
        command = [sys.executable, "-B", script, name]
        tool = json.loads(subprocess.check_output(command, cwd=work))
        assert tool["name"] == name
        schema = tool["inputSchema"]
        fields = schema["properties"]
        assert schema == dict(type="object", properties=fields, required=[], additionalProperties=False)
        if name == "runtime.resources":
            assert set(fields) == {"instances"}
            all_rows, page = fields["instances"]["oneOf"]
            assert all_rows["enum"] == ["all"]
            assert not page["required"] and not page["additionalProperties"]
            assert set(page["properties"]) == {"provider", "instance", "after", "limit"}
            limit = page["properties"]["limit"]
            assert (limit["minimum"], limit["default"], limit["maximum"]) == (1, 64, 256)
            assert page["properties"]["instance"]["minimum"] == 1
            assert page["properties"]["after"]["default"] == 0
        else:
            assert set(fields) == {"level", "instances"}
            assert fields["instances"] == all_rows
            assert fields["level"]["type"] == "string"
            assert fields["level"]["enum"] == ["warning", "critical"]
    observe = json.loads(subprocess.check_output([sys.executable, "-B", script, "observe"], cwd=work))
    target = observe["inputSchema"]["properties"]["demandTarget"]
    assert target["type"] == "string" and target["minLength"] == 1 and target["maxLength"] == 128
    playback = json.loads(subprocess.check_output([sys.executable, "-B", script, "playback.start"], cwd=work))
    schema = playback["inputSchema"]
    assert schema["required"] == ["space", "id"]
    assert schema["properties"]["waitReady"]["type"] == "boolean"
    assert schema["properties"]["waitReady"]["default"] is True
    assert schema["properties"]["lengthFrames"]["minimum"] == 1
    assert schema["properties"]["lengthFrames"]["maximum"] == 2147483647
    keys = {"editor", "observer", "viewId"}
    assert keys | {"player"} <= schema["properties"].keys()
    guard, = schema["allOf"]
    assert {tuple(x["required"]) for x in guard["if"]["anyOf"]} == {(k,) for k in keys}
    assert set(guard["then"]["required"]) == keys and guard["then"]["not"] == {"required": ["player"]}
    for key in ("observer", "viewId"):
        assert schema["properties"][key]["minLength"] == 1
    editor = schema["properties"]["editor"]["pattern"]
    assert re.fullmatch(editor, "desk.listen/mix")
    assert not any(re.fullmatch(editor, name) for name in ("mix", "pkg/", "/mix", "pkg/mix/other"))
    for source in sorted((SDK / "validator").glob("*.zig")):
        for root in (kit, host):
            assert (root / "validator" / source.name).read_bytes() == source.read_bytes()
    for page in (kit / "docs").iterdir():
        assert page.read_bytes() == (SDK / "docs" / page.name).read_bytes()

    # A local edit to either generated declaration must be detected without
    # changing the edited file or writing it back into the independent SDK.
    damaged = [host / "protocol.zig", host / "validator/manifest.zig", kit / "docs/Tools.md"]
    for path in damaged:
        expected = path.read_bytes()
        path.write_bytes(b"changed")
        invoke("--check", rejected=path)
        assert path.read_bytes() == b"changed"
        invoke("--generate")
        assert path.read_bytes() == expected
    source = kit / "validator/manifest.zig"
    source.write_bytes(source.read_bytes() + b"\n// Author change\n")
    target = host / "validator/manifest.zig"
    invoke("--check", rejected=target)
    invoke("--generate")
    assert target.read_bytes() == source.read_bytes()
    extra = host / "validator/extra.zig"
    extra.write_bytes(b"unknown")
    for mode in ("--check", "--generate"):
        invoke(mode, rejected=extra)
        assert extra.read_bytes() == b"unknown"
    extra.unlink()
    invoke("--check")
    return dict(validators=len(list((host / "validator").glob("*.zig"))), monitorFields=sorted(keys),
                documents=len(list((kit / "docs").iterdir())),
                repaired=[str(p.relative_to(work)) for p in damaged], unknownPreserved=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.getenv("CUTRANS_SCRATCH_DIR")) as temp:
        print(json.dumps(check(Path(temp)), ensure_ascii=False))
