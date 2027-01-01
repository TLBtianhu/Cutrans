#!/usr/bin/env python3
"""大文件夹的规则。What is packed anywhere in it opens somewhere else, and the host needs nothing from where it came from."""
import argparse, base64, json, os, shutil, subprocess, sys, tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "sdk")]
from plugins import profile_root as r
from plugins import repository_cli as repo


def clone(a, b):
    b.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["/bin/cp", "-Rc", a, b], check=True)


def small(root, name, target):
    """One environment and exactly the packages it needs. It is a big folder too."""
    r.new(target)
    clone(root / "Environments" / name, target / "Environments" / name)
    notes = {json.loads(p.read_bytes())["digest"]: p.parent for p in (root / "Packages").glob("*/*/package.json")}
    for digest in r.environment(target / "Environments" / name).values():
        place = notes[digest]
        clone(place, target / place.relative_to(root))


def observe(home, name, host, runtime, work, locked):
    """Every composition at three moments, whatever its format lets one ask."""
    from client import Client, ToolError
    c = Client(host, home=home, mode="isolated")
    c.env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/", CUTRANS_HOME=str(home), CUTRANS_RUNTIME=str(runtime))
    if locked:
        rules = work / "rules.sb"
        rules.write_text(f'(version 1)(allow default)(deny network*)(deny file-read-data (subpath "{Path.home().resolve()}"))'
                         f'(allow file-read-data (subpath "{host.parents[2]}") (subpath "{runtime.parent}") (subpath "{work}") (subpath "{home}"))')
        c.command = ["/usr/bin/sandbox-exec", "-f", str(rules), *c.command]
    seen = {}
    with c:
        space = c.call("open", environment=name)["space"]
        for n in c.call("state", space=space)["comps"]:
            for t in (0, 36, 120):
                time, sound, sight = dict(t=t), dict(rate=48000, frames=2048), dict(width=320, height=180)
                for request in (time | sound | sight | dict(signal="both"), time | sound, time | sight, {}):
                    try:
                        item = c.call("observe", space=space, id=int(n), request=request)
                        # A frame handle is scoped to one open session, not a file identity.
                        handle = item.pop("frame", None)
                        if handle is not None:
                            assert c.call("frame.release", space=space, frame=handle)["released"]
                        seen[n, t] = item
                    except ToolError as e:
                        seen[n, t] = str(e)
                    if "UnknownRequestField" not in seen[n, t]:
                        break
    return seen


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument("--host", type=Path, required=True)
    p.add_argument("--runtime", type=Path, required=True)
    p.add_argument("--services", type=Path, help="独立服务包目录，默认读取发行目录的 Plugins")
    o = p.parse_args()
    root, host, runtime, checks = o.root.resolve(), o.host.resolve(), o.runtime.resolve(), 0
    if not o.services:
        kit = host.parents[3] / "SDK"
        sys.path.insert(0, str(kit))
    import client
    if not o.services and not (kit / "client.py").samefile(client.__file__):
        p.error("需要同一发行目录的公开 SDK")

    def check(ok, what):
        nonlocal checks
        if not ok:
            raise AssertionError(what)
        checks += 1

    with tempfile.TemporaryDirectory(prefix="cutrans-root-", dir=os.environ.get("CUTRANS_SCRATCH_DIR")) as tmp:
        work = Path(tmp).resolve()
        names = sorted(p.name for p in (root / "Environments").iterdir())

        # 1 每一层单独打包，拆到别处
        env = root / "Environments" / names[0]
        one = next((root / "Packages" / "ct.edit").iterdir())
        for i, layer in enumerate((root / "Environments", env, env / "Compositions", one.parent, one)):
            tar = work / f"{i}.tar"
            r.pack(layer, tar)
            check(str(root).encode() not in tar.read_bytes(), f"{layer.name} 的包里有原来的位置")
            moved = r.unpack(tar, work / f"新家{i}")
            r.check(moved)
            listed = lambda at: {str(f.relative_to(at)): r.digest(f) for f in at.rglob("*") if f.is_file()}
            check(listed(moved) == listed(layer), f"{layer.name} 搬走后变了")

        # 2 搬走的大文件夹直接打开，看不到这台电脑上的其他东西
        def carried(i, name):
            a, b = work / f"a{i}", work / f"b{i}"
            small(root, name, a / "小的")
            r.pack(a / "小的", a / "x.tar")
            moved = r.unpack(a / "x.tar", b / "换了 名字的 地方")
            check("要的插件都在" in r.check(moved), name + " 带的插件不全")
            # Services are properties of each runtime, not the environment.
            for family in (a / "小的", moved):
                client.install_services(host, family, o.services or host.parents[3] / "Plugins",
                                 env=dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work),
                                          TMPDIR=str(work) + "/", CUTRANS_RUNTIME=str(runtime)),
                                 services=["mcp", "encode.png", "encode.wav"])
            content = r.encode({str(f.relative_to(moved)): r.digest(f) for f in moved.rglob("*") if f.is_file()})
            for w in (a, b):
                (w / "run").mkdir()
            with ThreadPoolExecutor(2) as pool:
                before, after = pool.map(lambda x: observe(*x), ((a / "小的", name, host, runtime, a / "run", False), (moved, name, host, runtime, b / "run", True)))
            check(before == after, name + " 搬走后画面或声音不同")
            good = {k[0] for k, v in after.items() if isinstance(v, dict)}
            failed = [(k, v) for k, v in after.items() if isinstance(v, str)]
            check(not failed and len(after) == 3 * len(good), f"{name} 部分时刻无法求值 {failed[:3]}")
            shutil.rmtree(moved / "Cache"), (moved / "Cache").mkdir()
            check(content == r.encode({str(f.relative_to(moved)): r.digest(f) for f in moved.rglob("*") if f.is_file()}), name + " 只是看看就改了内容")
            print(f"{name}：{len(good)} 份合成，{len(after)} 处画面、声音或数据一致")

        with ThreadPoolExecutor(4) as pool:
            list(pool.map(carried, range(len(names)), names))

        # 3 坏的要拒绝
        def broken(what, expect, damage):
            t = work / "坏的"
            shutil.rmtree(t, ignore_errors=True)
            small(root, names[0], t)
            e = t / "Environments" / names[0]
            damage(t, e)
            try:
                r.check(t)
            except r.Problem as error:
                return check(expect in str(error), f"{what}，说明不清楚：{error}")
            raise AssertionError(what + " 应当拒绝")

        def edit(path, change):
            d = json.loads(path.read_bytes())
            change(d)
            r.write(path, r.encode(d))

        first = lambda e: next((e / "Compositions").iterdir())
        for address in ("/Users/someone/a.wav", "~/Music/a.wav", "../别的环境/Assets/1.wav", "file:///a.wav", "C:\\a.wav"):
            broken("合成指向 " + address, "指向了外面", lambda t, e: edit(first(e), lambda d: d.update(title=address)))
        broken("链接文件", "链接", lambda t, e: (e / "捷径").symlink_to("/etc/hosts"))
        broken("漏带数据目录标记", "root.json", lambda t, e: (t / "root.json").unlink())
        broken("错误的数据目录格式", "root.json", lambda t, e: edit(t / "root.json", lambda d: d.update(format="wrong")))
        broken("手改过的合成", "被改过", lambda t, e: edit(first(e), lambda d: d.update(title="手改")))
        broken("发号记录倒退", "发号", lambda t, e: r.write(e / "next", b"1\n"))
        broken("分组里有不存在的编号", "不存在", lambda t, e: edit(e / "environment.json", lambda d: d["folders"].update({"多的": [99999]})))
        broken("对照表少一个插件", "对照表", lambda t, e: edit(e / "environment.json", lambda d: d.update(plugins={})))
        broken("插件文件被改", "内容变了", lambda t, e: next(t.glob("Packages/*/*/*.cti")).open("ab").write(b" ") and None)
        broken("插件多出文件", "收据不符", lambda t, e: (next(t.glob("Packages/*/*")) / "多的").write_text("x") and None)
        broken("错误的依赖", "收据不符", lambda t, e: edit(next(t.glob("Packages/*/*/package.json")),
                                                       lambda d: d.update(requires=["invalid"])))
        broken("错误的包摘要", "收据不符", lambda t, e: edit(next(t.glob("Packages/*/*/package.json")),
                                                         lambda d: d.update(digest="0"*64)))
        broken("安装预设不应跟随作品", "installWith", lambda t, e: edit(next(t.glob("Packages/*/*/package.json")),
                                                      lambda d: d.update(installWith={"canvas":"example.canvas"})))
        source = next(one.glob("*.cti"))
        archive = json.loads(source.read_bytes())
        spec = json.loads(archive["manifest"])
        rejected = (45, 47, 46.0, "46")
        for abi in rejected:
            spec["abi"] = abi
            archive["manifest"] = json.dumps(spec)
            archive["sha256"] = r.sha(archive["manifest"].encode() + b"\0" + base64.b64decode(archive["bitcode"]))
            sample = work / f"wrong-{abi}.cti"
            r.write(sample, r.encode(archive))
            try:
                r.plugin(work / "拒绝错误接口", sample)
            except r.Problem as error:
                check("ABI 46" in str(error) and not (work / "拒绝错误接口").exists(), "出错前不得落包")
            else:
                raise AssertionError(f"ABI {abi} 不应被安装")
        # An older source can supply a complete and correctly hashed package.
        # The reference downloader must reject it before publishing its receipt.
        source, target = work / "远程源", work / "测试安装"
        old_spec = dict(abi=45, name="test.data", title="数据")
        text = json.dumps(old_spec)
        stamp = r.sha(text.encode() + b"\0")
        data = work / "test.data.cti"
        r.write(data, r.encode(dict(manifest=text, bitcode="", sha256=stamp)))
        repo.publish(source, [(old_spec, stamp, "any", "数据", [(data.name, data)])])
        try:
            repo.Manager(target, [str(source)]).install(["test.data"])
        except r.Problem as error:
            check("test.data" in str(error) and "ABI 46" in str(error)
                  and not (target / "Packages/test.data").exists(), "下载入口应阻止旧版包就位")
        else:
            raise AssertionError("下载入口未检查 ABI")
        t = work / "少插件"
        small(root, names[0], t)
        shutil.rmtree(next(t.glob("Packages/*")))
        check("缺内容" in r.check(t), "少了插件没有说出来")

        # 4 整个打包时不带缓存和没下完的
        t = work / "整个"
        small(root, names[0], t)
        (t / "Cache/x").write_text("x"), (t / "Downloads/y").write_text("y")
        r.pack(t, work / "whole.tar")
        moved = r.unpack(work / "whole.tar", work / "整个搬走")
        check((moved / "Cache").is_dir() and not (moved / "Cache/x").exists() and not (moved / "Downloads/y").exists(), "带上了缓存")
    if proof := os.environ.get("CUTRANS_PROOF_DIR"):
        r.write(Path(proof) / "root-check.json", r.encode(dict(checks=checks, host=r.digest(host),
                environments=names, runtime=r.digest(runtime), sdkClient=r.digest(Path(client.__file__)), rejectedABI=rejected)))
    print(f"大文件夹检查通过，{checks} 项")


if __name__ == "__main__":
    main()
