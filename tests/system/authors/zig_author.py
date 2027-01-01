#!/usr/bin/env python3
"""Build from standalone SDK copies. On macOS exercise the signed ABI 46 host via MCP."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from unittest.mock import patch
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))
import freeze
TARGETS = ("aarch64-macos", "aarch64-linux-gnu", "x86_64-linux-gnu")
NAMES = ("demo.scale", "demo.dial")
ZIG = os.environ.get("ZIG", "zig")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def inspect(bitcode, target):
    triple = re.search(rb"(aarch64|arm64|x86_64)-(apple-macosx[.0-9]+-unknown|unknown-linux[.0-9]+-gnu[.0-9]+)",
                       bitcode)[0].decode()
    assert triple.startswith(("arm64-apple-", "aarch64-apple-") if target == TARGETS[0]
                             else target.split("-")[0] + "-unknown-linux")
    ir = subprocess.check_output([ZIG, "-cc1", "-triple", triple, "-Werror=override-module",
                                  "-emit-llvm", "-x", "ir", "-", "-o", "-"], input=bitcode).decode()
    assert not re.search(r"^@\S+ = alias ", ir, re.MULTILINE)
    return triple, ir


def packs(sdk, source, out, target):
    out.mkdir(parents=True)
    result = {}
    for name in NAMES:
        dest = out / (name + ".cti")
        deps = ["--lib", source / "demo.scale"] if name == "demo.dial" else []
        subprocess.run([sys.executable, "-B", sdk / "pack.py", source / name, dest, "--target", target, *deps],
                       cwd=out, check=True, stdout=subprocess.DEVNULL)
        data = dest.read_bytes()
        obj = json.loads(data)
        bitcode = base64.b64decode(obj["bitcode"], validate=True)
        assert set(obj) == {"sha256", "manifest", "bitcode"}
        assert json.loads(obj["manifest"]) == json.loads((source / name / "plugin.json").read_text())
        assert sha(obj["manifest"].encode() + b"\0" + bitcode) == obj["sha256"]
        triple, ir = inspect(bitcode, target)
        for location in (sdk, source, out, ROOT, Path.home()):
            assert str(location) not in ir and os.fsencode(location) not in bitcode
        entries = set(re.findall(r"^define .*?@(\w+)\(", ir, re.MULTILINE))
        expected = {"dial_scale"} if name == NAMES[0] else {
            "ct_render", "ct_action", "ct_play", "ct_draw", "ct_interact"}
        assert expected <= entries, entries
        result[name] = {"sha256": sha(data), "triple": triple, "functions": sorted(expected)}
    return result


def edge_cases(work):
    sys.path.insert(0, str(work / "author/SDK"))
    import pack
    path = work / "作者 乙/edge"
    path.mkdir()
    manifest, zig, c = [path / f"plugin.{ext}" for ext in ("json", "zig", "c")]
    info = dict(abi=46, name="test.edge", title="测试")
    manifest.write_text(json.dumps(info))
    rejected = []

    def build():
        return json.loads(pack.build(path, TARGETS[0]))

    def reject(reason):
        try:
            build()
        except ValueError as error:
            assert reason in str(error), error
            rejected.append(reason)
        else:
            raise AssertionError("missing diagnostic " + reason)

    assert build()["bitcode"] == ""
    zig.write_text("""
        const V = ?*const anyopaque;
        export fn ct_render(_: V, _: V) V { return null; }
        export fn ct_play(_: V, _: V) V { return null; }
        export fn message() [*:0]const u8 { return "@plugin.message = alias literal"; }
    """)
    with patch.object(subprocess, "check_output", side_effect=["0.17.1", "clang version 23.0"]):
        reject("LLVM 22.1.8")
    _, ir = inspect(base64.b64decode(build()["bitcode"]), TARGETS[0])
    assert "@plugin.message = alias literal" in ir
    for entry in ("ct_render", "ct_play"):
        assert re.search(r"^define .*?@" + entry + r"\(", ir, re.MULTILINE)
    manifest.write_text(json.dumps(dict(info, link=["demo.scale"])))
    reject("requires")
    manifest.write_text(json.dumps(dict(info, projection="test.level", formats={"test.level": {}},
                                        schema={"type": "object", "fields": {}})))
    zig.write_text("export fn ct_render() i32 { return 1; }")
    reject("ct_render 应为")
    zig.write_text("export fn helper() i32 { return 1; }")
    reject("缺少清单声明的入口")
    manifest.write_text(json.dumps(info))
    c.write_text(f'const char *origin(void) {{ return "{path}"; }}')
    reject("一个编译单元")
    zig.unlink()
    reject("绝对路径")
    return rejected


def check_first_row(encoded, guides):
    png = base64.b64decode(encoded)
    assert png[16:29] == bytes.fromhex("00000007000000040806000000")
    data = bytearray()
    offset = 8
    while offset < len(png):
        length = int.from_bytes(png[offset:offset+4], "big")
        if png[offset+4:offset+8] == b"IDAT":
            data += png[offset+8:offset+8+length]
        offset += length + 12
    raw = zlib.decompress(data)
    # On row zero the previous row is all zeroes, including for Paeth.
    mode, row = raw[0], bytearray(raw[1:29])
    assert mode in range(5)
    for i in range(4, len(row)):
        left = row[i-4]
        delta = (0, left, 0, left // 2, left)[mode]
        row[i] = (row[i] + delta) & 255
    expected = [(22, 188, 153, 255)] + [(33, 42, 58, 255)] * 6
    if guides:
        expected[3] = (255, 216, 99, 255)
    assert row == b"".join(map(bytes, expected)), row


def exercise(exe, home, scale, dial):
    from client import Client, ToolError

    prepare_services(exe, home)
    def connect():
        return Client(exe, home=home, mode="isolated")

    with connect() as c:
        for name, folder in zip(NAMES, (scale, dial)):
            assert c.call("install", path=str(folder / (name + ".cti")))["name"] == name
        c.call("env.create", environment="dial")
        s = c.call("open", environment="dial")["space"]
        i = c.call("create", space=s, plugin="demo.dial")["id"]
        target = dict(space=s, id=i)
        editor = "demo.dial/main"
        request = {"width": 7, "height": 4}
        baseline = c.call("observe", **target)
        assert baseline["value"] == {"fraction": 0.25, "reading": 0.25}
        assert c.call("observe", **target, request={"unit": "percent"})["value"]["reading"] == 25
        player = c.call("observe", **target, request=request, player="demo.dial")["image"]
        left = dict(space=s, observer="one", viewId="edit")
        right = dict(space=s, observer="two", viewId="edit")
        c.call("view", **left, id=i, editor=editor, settings={"guides": False})
        c.call("view", **right, id=i, editor=editor)
        plain = c.call("observe", **left, id=i, request=request, editor=editor)
        guides = c.call("observe", **right, id=i, request=request, editor=editor)
        assert plain["image"] == player
        assert plain["revision"] == guides["revision"] == baseline["revision"]
        check_first_row(player, False)
        check_first_row(guides["image"], True)
        for end in ("cancel", "up"):
            frame = c.call("observe", **left, id=i, editor=editor, request={"width": 200, "height": 16})
            for phase, x in (("down", 50), ("drag", 120), (end, 160)):
                reply = c.call("pointer", **left, observation=frame["observation"], phase=phase, x=x, y=4)
                if phase != "up":
                    assert reply["revision"] == baseline["revision"]
                    assert c.call("observe", **right, id=i)["value"] == baseline["value"]
                else:
                    assert reply["revision"] == baseline["revision"] + 1
                    assert c.call("observe", **right, id=i)["value"]["fraction"] == 0.8
        c.call("undo", space=s)
        assert c.call("observe", **target)["value"] == baseline["value"]
        for n in (0, 1, 0.75):
            c.call("action", **target, plugin="demo.dial", name="set", args={"value": n})
            assert c.call("observe", **target, request={"unit": "percent"})["value"]["reading"] == n * 100
        try:
            c.call("action", **target, plugin="demo.dial", name="set", args={"value": 1.5})
        except ToolError:
            pass
        else:
            raise AssertionError("accepted amount > 1")
        environment = c.call("state", space=s)["environment"]
    with connect() as c:
        s = c.call("open", environment=environment)["space"]
        assert c.call("observe", space=s, id=i)["value"]["fraction"] == 0.75
    return [sha(base64.b64decode(image)) for image in (player, guides["image"])]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--pack-only", action="store_true")
    parser.add_argument("--release", type=Path, default=freeze.release)
    args = parser.parse_args()
    release = args.release.resolve()
    report = {"targets": {}}
    if not args.pack_only:
        report["host"] = freeze.verify(release)["version"]
        exe = release / freeze.app / freeze.binary
        sys.path.insert(0, str(release / "SDK"))
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        work = Path(tmp)
        os.environ["TMPDIR"] = tmp
        for label in ("author", "作者 乙"):
            sdk = shutil.copytree(freeze.kit if args.pack_only else release / "SDK", work / label / "SDK")
            for lang in ("zig", "c"):
                source = work / label / lang
                for name in NAMES:
                    folder = source / name
                    folder.mkdir(parents=True)
                    example = sdk / "example" / name
                    shutil.copyfile(example / "plugin.json", folder / "plugin.json")
                    unit = example / "plugin.zig" if lang == "zig" else ROOT / "tests/system/fixtures/c" / (name + ".c")
                    shutil.copyfile(unit, folder / ("plugin." + lang))
                for target in TARGETS:
                    result = packs(sdk, source, source / target, target)
                    saved = report["targets"].setdefault(target, {}).setdefault(lang, result)
                    assert result == saved, f"relocated builds differ for {target} {lang}"
        report["rejected"] = edge_cases(work)
        if not args.pack_only:
            report["runs"] = []
            for a in ("zig", "c"):
                for b in ("zig", "c"):
                    inputs = [work / "author" / lang / TARGETS[0] for lang in (a, b)]
                    images = exercise(exe, work / (a + "-" + b), *inputs)
                    assert report.setdefault("images", images) == images
                    report["runs"].append({"scale": a, "dial": b})
    dest = Path(os.environ["CUTRANS_PROOF_DIR"]) / ("zig-pack.json" if args.pack_only else "zig-author.json")
    dest.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(f"{len(TARGETS)} targets × C/Zig × two locations verified. {len(report.get('runs', []))} isolated runs. {dest}")


if __name__ == "__main__":
    main()
