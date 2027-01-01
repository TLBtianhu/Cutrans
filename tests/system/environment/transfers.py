"""End-to-end checks for directory transfers, copies and mixed folders."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services

SDK = Path(__file__).resolve().parents[3] / "sdk"
sys.path.insert(0, str(SDK))
from client import Client, ToolError
import disk


def packages(tmp):
    # Build outside the host tree through the public SDK. Include nested refs,
    # assets and ordinary numbers that deliberately look like source IDs.
    plugin = tmp / "test.bundle"
    plugin.mkdir()
    row = dict(type="object", fields=dict(
        input=dict(type="ref", format="test.sum"),
        sample=dict(type="asset"), number=dict(type="integer")))
    logic = dict(type="object", fields=dict(
        amount=dict(type="integer"), rows=dict(type="array", identity=True, items=row)))
    manifest = dict(abi=49, name=plugin.name, title="合计", requires=["demo.scale"],
                    formats={"test.sum": dict(present="value")}, projection="test.sum", schema=logic)
    (plugin / "plugin.json").write_text(json.dumps(manifest))
    (plugin / "plugin.c").write_text(r"""
#include "Cutrans.h"
CTV ct_render(CT *c, CTV values) {
    double total = c->number(c->get(values, "amount"));
    CTV rows = c->get(values, "rows");
    for (size_t i=0; i<c->count(rows); i++) {
        CTV row = c->at(rows, i);
        uint64_t src = (uint64_t)c->number(c->get(row, "input"));
        uint64_t sample = (uint64_t)c->number(c->get(row, "sample"));
        if (src) total += c->number(c->get(c->read(c, src, NULL), "sum"));
        if (sample) {
            size_t length=0;
            const unsigned char *p = c->data(c->asset(c,sample), &length);
            if (!p || !length) return c->fail(c, "missing bytes");
            total += p[0];
        }
    }
    CTV out = c->object(c);
    c->put(c,out,"sum",c->num(c,total));
    return out;
}
""")
    for src in [SDK / "example/demo.scale", plugin, SDK / "example/demo.dial"]:
        path = tmp / (src.name + ".cti")
        subprocess.run([sys.executable, "-B", SDK / "pack.py", src, path],
                       check=True, cwd=tmp, stdout=subprocess.DEVNULL)
        yield path


def failure(client, op, reason, **args):
    try:
        client.call(op, **args)
    except ToolError as exc:
        assert reason in exc.payload["message"], exc
    else:
        raise AssertionError((op, reason, args))


def desktop(exe, runtime, tmp):
    home = tmp / "desktop"
    profile = dict(os.environ, CUTRANS_RUNTIME=str(runtime), CUTRANS_HOME=str(home))
    audio = tmp / "录音.wav"
    audio.write_bytes(b"\x00\x03\xff\x00")
    prepare_services(exe, home, runtime=runtime)
    connection = Client(exe, home=home, mode="isolated")
    connection.env.update(profile)
    with connection as c:
        for name in ("demo.scale", "demo.dial"):
            c.call("install", path=str(tmp / (name + ".cti")))
        for name, label in (("主场景", "海面"), ("夜航", "信号源")):
            c.call("env.create", environment=name)
            space = c.call("open", environment=name)["space"]
            comp = c.call("create", space=space, plugin="demo.dial", title=label)["id"]
            c.call("asset.import", space=space, path=str(audio))
            c.call("folder.set", space=space, name="前景", ids=[comp])

    def run(script):
        result = json.loads(subprocess.check_output([
            exe, "--studio", "--silent", "--environment", "主场景",
            f"--nanoui-snapshot={tmp / 'organize.png'}", "--nanoui-dark",
            "--nanoui-script=click:分组与素材;" + script,
        ], env=profile, timeout=40))
        assert not result["message"], result
        return disk.read(home / "Environments/主场景")

    grouped = run("click:新分组;type:内景;click:录音.wav;")
    assert grouped["folders"] == {"前景": [1], "内景": [2]}
    copied = run("click:跨环境复制;click:夜航;click:信号源;click:复制所选合成;")
    assert copied["comps"]["3"]["title"] == "信号源"
    target = tmp / "导出目录"
    run("click:另存与导出;click:新环境名称;type:本地副本;click:另存环境;"
        f"click:要创建的新目录的绝对路径;type:{target};click:导出环境;")
    assert disk.read(home / "Environments/本地副本") == copied
    assert disk.read(target / "Environments/主场景") == copied
    assert len(disk.packages(target)) == 2
    lean = tmp / "不带插件"
    run(f"click:另存与导出;click:附带所需插件;click:要创建的新目录的绝对路径;type:{lean};click:导出环境;")
    assert disk.files(lean) == disk.files(target / "Environments/主场景")
    restored = tmp / "素材副本.wav"
    removed = run(f"click:素材;click:录音.wav;click:导出文件的绝对路径;type:{restored};"
                  "click:导出原件;click:删除素材;click:确认删除;")
    assert restored.read_bytes() == audio.read_bytes()
    assert removed["assets"] == {} and removed["folders"] == {"前景": [1]}
    added = run(f"click:素材;click:素材文件的绝对路径，也可以把文件拖进来;type:{audio};click:导入路径;")
    assert len(added["assets"]) == 1
    print("NanoUI groups, source selection, copy, local save, export and asset round-trip passed")


def check(exe, runtime, tmp):
    def client(home):
        prepare_services(exe, tmp / home, runtime=runtime, services="mcp")
        c = Client(exe, home=tmp / home, mode="isolated")
        c.env.update(CUTRANS_RUNTIME=str(runtime), HOME=str(tmp), TMPDIR=str(tmp) + "/")
        return c

    media = tmp / "音符.bin"
    media.write_bytes(b"\x03\x00\xff\x01")
    full, lean = tmp / "完整目录", tmp / "仅作品"
    with client("one") as c:
        for archive in packages(tmp):
            c.call("install", path=str(archive))
        c.call("env.create", environment="源")
        c.call("env.create", environment="目标")
        src = c.call("open", environment="源")["space"]
        dst = c.call("open", environment="目标")["space"]
        blank = c.call("blank")["space"]
        listing = c.call("env.list")
        assert sorted(listing["environments"]) == sorted(["源", "目标"])
        assert {s["space"]: s["environment"] for s in listing["spaces"]} == {src: "源", dst: "目标", blank: ""}

        def state(space=src):
            return c.call("state", space=space)

        def create(space, **values):
            return c.call("create", space=space, plugin="test.bundle", values=values)["id"]

        sample = c.call("asset.import", space=src, path=str(media))["id"]
        extra = c.call("asset.import", space=src, path=str(media))["id"]
        leaf = create(src, amount=5)
        row = dict(input=leaf, sample=sample, number=leaf)
        branch = create(src, rows=[row, row, {}])
        top = create(src, rows=[dict(input=branch), row])
        unused = create(src, amount=99)
        assert c.call("observe", space=src, id=top)["value"]["sum"] == 24
        group = dict(space=src, name="工作台", ids=[top, sample, unused, extra])
        rev = c.call("folder.set", **group)["revision"]
        assert c.call("folder.set", **group)["revision"] == rev
        c.call("folder.set", space=src, name="第二组", ids=[unused])
        failure(c, "folder.set", "StaleRevision", **group, revision=rev)
        failure(c, "folder.set", "MissingFolderMember", space=src, name="坏组", ids=[999])
        failure(c, "folder.set", "DuplicateFolderMember", space=src, name="坏组", ids=[top, top])
        c.call("delete", space=src, id=unused)
        c.call("asset.delete", space=src, id=extra)
        assert state()["folders"] == {"工作台": [top, sample]}
        c.call("undo", space=src)
        c.call("undo", space=src)
        assert state()["folders"] == {"工作台": group["ids"], "第二组": [unused]}
        c.call("folder.set", space=src, name="第二组", ids=[])
        original = state()

        for i in range(unused + 1):
            create(dst, amount=i)
        before = state(dst)
        request = {"from": src, "space": dst, "roots": [top, branch]}
        failure(c, "env.copy", "StaleRevision", **request, revision=0)
        failure(c, "env.copy", "StaleRevision", **request, sourceRevision=0)
        failure(c, "env.copy", "MissingComposition", **(request | {"roots": [top, sample]}))
        assert state(dst) == before
        result = c.call("env.copy", **request, revision=before["revision"], sourceRevision=original["revision"])
        assert result["revision"] == before["revision"] + 1
        ids = {int(k): v for k, v in result["map"].items()}
        assert set(ids) == {top, branch, leaf, sample}
        assert result["ids"] == [ids[top], ids[branch]] and min(ids.values()) >= before["next"]
        after = state(dst)
        assert after["folders"] == {} and state() == original
        new = after["comps"][str(ids[branch])]["values"]["rows"]
        old = original["comps"][str(branch)]["values"]["rows"]
        assert new == [r | {"input": ids[leaf], "sample": ids[sample]} if r["input"] else r for r in old]
        assert c.call("observe", space=dst, id=ids[top])["value"]["sum"] == 24
        c.call("undo", space=dst)
        assert state(dst)["comps"] == before["comps"] and state(dst)["assets"] == {}
        c.call("redo", space=dst)
        assert state(dst)["comps"] == after["comps"] and state(dst)["assets"] == after["assets"]
        assigned = c.call("env.copy", **(request | {"space": blank}))
        c.call("env.export", space=blank, path=str(tmp / "未绑定"))
        saved = c.call("env.save", space=blank, environment="另存")
        assert saved["environment"] == "另存" and state(blank)["environment"] == ""
        failure(c, "env.save", "PathAlreadyExists", space=blank, environment="另存")
        c.call("close", space=blank)
        assert len(c.call("env.list")["environments"]) == 3
        saved_space = c.call("open", environment="另存")["space"]
        assert c.call("observe", space=saved_space, id=assigned["ids"][0])["value"]["sum"] == 24

        exported = c.call("env.export", environment="源", path=str(full), includePackages=True)
        assert exported["revision"] == original["revision"] and exported["packages"] == original["packages"]
        assert {p.name for p in full.iterdir()} == {"root.json", "Environments", "Packages"}
        inner = full / "Environments/源"
        sha = original["assets"][str(sample)]["sha"]
        assert original["assets"][str(extra)]["sha"] == sha
        assert {p.name for p in (inner / "Assets").iterdir()} == {f"{sample}.bin", f"{extra}.bin"}
        assert (inner / "Assets" / f"{sample}.bin").read_bytes() == media.read_bytes()
        assert set(disk.packages(full)) == {"test.bundle", "demo.scale"}
        failure(c, "env.export", "PathAlreadyExists", space=src, path=str(full))
        c.call("close", space=src)
        c.call("env.export", environment="源", path=str(lean))
        assert {p.name for p in lean.iterdir()} == {"Assets", "Compositions", "environment.json", "next"}
        assert disk.files(lean) == disk.files(inner)
        assert c.call("observe", space=dst, id=ids[top])["value"]["sum"] == 24

    with client("two") as c:
        empty = tmp / "不存在的作品"
        empty.mkdir()
        failure(c, "env.import", "FileNotFound", path=str(empty), environment="无内容")
        assert not list(empty.iterdir())
        failure(c, "env.import", "MissingPackage", path=str(lean), environment="不完整")
        broken = tmp / "损坏"
        shutil.copytree(full, broken)
        content = broken / "Environments/源"
        marker = content / "next"
        assert marker.read_bytes() == f"{original['next']}\n".encode()
        marker.unlink()
        failure(c, "env.import", "FileNotFound", path=str(broken), environment="缺编号")
        for malformed in [b"0\n", b"1\n", b"01\n", b"2_9\n", b"9007199254740992\n", b"10"]:
            marker.write_bytes(malformed)
            failure(c, "env.import", "InvalidNextId", path=str(broken), environment="坏编号")
        marker.write_bytes((inner / "next").read_bytes())
        snapshot = content / f"Compositions/{branch}.cut"
        original_bytes = snapshot.read_bytes()
        bad = json.loads(original_bytes)
        bad["values"]["rows"][0]["input"] = 999
        snapshot.write_text(json.dumps(bad))
        failure(c, "env.import", "MissingComposition", path=str(broken), environment="坏引用")
        assert [p["name"] for p in c.call("plugins")["plugins"]] == ["ct.mcp"]
        assert {entry.name for entry in (tmp / "two/Packages").iterdir()} == {"ct.mcp"}
        snapshot.write_bytes(original_bytes)
        payload_file = content / "Assets" / f"{sample}.bin"
        payload_file.unlink()
        failure(c, "env.import", "FileNotFound", path=str(broken), environment="缺原件")
        payload_file.write_bytes(b"X")
        failure(c, "env.import", "AssetSizeMismatch", path=str(broken), environment="长度不符")
        payload_file.write_bytes(b"XXXX")
        failure(c, "env.import", "AssetDigestMismatch", path=str(broken), environment="摘要不符")
        payload_file.unlink()
        payload_file.symlink_to(media)
        failure(c, "env.import", "InvalidAssetFile", path=str(broken), environment="外部文件")
        payload_file.unlink()
        payload_file.write_bytes(media.read_bytes())
        snapshot = content / "environment.json"
        original_bytes = snapshot.read_bytes()
        bad = json.loads(original_bytes)
        bad["assets"][str(sample)]["sha256"] = "../" + sha[3:]
        snapshot.write_text(json.dumps(bad))
        failure(c, "env.import", "InvalidAssetDigest", path=str(broken), environment="摘要格式错误")
        snapshot.write_bytes(original_bytes)
        archive = next(broken.glob("Packages/test.bundle/*/test.bundle.cti"))
        payload = json.loads(archive.read_bytes())
        payload["sha256"] = "0" * 64
        archive.write_text(json.dumps(payload))
        failure(c, "env.import", "DigestMismatch", path=str(broken), environment="坏包")
        assert not c.call("env.list")["environments"] and [p["name"] for p in c.call("plugins")["plugins"]] == ["ct.mcp"]
        c.call("env.import", path=str(full), environment="接收")
        failure(c, "env.import", "PathAlreadyExists", path=str(full), environment="接收")
        c.call("env.import", path=str(lean), environment="已有依赖")
        assert len(c.call("env.list")["environments"]) == 2

    with client("two") as c:
        opened = c.call("open", environment="接收")["space"]
        restored = c.call("state", space=opened)
        for key in ("comps", "assets", "folders", "packages", "revision", "next"):
            assert restored[key] == original[key], key
        assert c.call("observe", space=opened, id=top)["value"]["sum"] == 24
        copied = tmp / "导出.bin"
        c.call("asset.export", space=opened, id=sample, path=str(copied))
        assert copied.read_bytes() == media.read_bytes()
    print("env.list, blank, folder.set, env.copy, env.save, env.export, env.import, rollback and restart passed")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as folder:
        os.environ.update(TMPDIR=folder, HOME=folder)
        check(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), Path(folder))
        if len(sys.argv) > 3:
            desktop(Path(sys.argv[3]).resolve(), Path(sys.argv[2]).resolve(), Path(folder))
