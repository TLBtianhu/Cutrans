#!/usr/bin/env python3
"""The repository rules, against a simulated server that misbehaves."""
import json, os, random, shutil, subprocess, tempfile, threading, time
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))
from plugins import repository_cli as r
from repository_fixture import publish_archives


def main(repo):
    checks = 0

    def check(ok, what):
        nonlocal checks
        if not ok:
            raise AssertionError(what)
        checks += 1

    def refused(what, call, expect):
        try:
            call()
        except r.Problem as e:
            return check(expect in str(e), f"{what}，说明不清楚：{e}")
        raise AssertionError(what + " 应当失败")

    with tempfile.TemporaryDirectory(prefix="cutrans-repository-", dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        work, servers = Path(tmp), []

        def start(folder, **k):
            s = r.serve(folder, 0, quiet=True, **k)
            threading.Thread(target=s.serve_forever, daemon=True).start()
            servers.append(s)
            return f"http://127.0.0.1:{s.server_port}"

        def clone(name):
            subprocess.run(["/bin/cp", "-Rc", repo, work / name], check=True)
            return work / name

        def installed(home, name):
            return sorted((home / "Packages" / name).glob("*/package.json"))

        def whole(home):
            for note in (home / "Packages").glob("*/*/package.json"):
                for f in json.loads(note.read_bytes())["files"]:
                    if r.sha((note.parent / f["path"]).read_bytes()) != f["sha256"]:
                        return False
            return True

        try:
            index = r.load(repo)
            rows = {x["name"]: x for x in index["packages"]}
            check(index["format"] == "cutrans.repository/2", "安装源格式不符")
            gui = rows["ct.gui"]
            check(gui["requires"] == ["ct.timeline"] and gui["services"] == ["gui"] and
                  set(gui["uses"]) == {"schema", "canvas"} and
                  gui["installWith"] == {"schema":"ct.ui.schema", "canvas":"ct.ui.canvas"},
                  "默认组件被写成桌面硬依赖，或安装预设不完整")
            check(not any(name.startswith("local.") or name == "ct.speech.models" for name in rows),
                  "个人资源进入公开仓库")
            # An empty profile gets the two recommended GUI components. The
            # drawing plugin ct.canvas is a separate authoring tool.
            groups = {}
            dependencies = {
                "ct.gui": {"ct.timeline", "ct.ui.schema", "ct.ui.canvas"},
                "ct.mcp": set(), "ct.wav": set(), "ct.png": set(),
                "ct.tts": {"ct.media", "ct.speech"},
                "ct.speech.apple": {"ct.speech"},
                "ct.speech.samples": {"ct.speech.assets"},
                "ct.speech.gsv5": {"ct.speech", "ct.speech.assets", "ct.speech.asr", "ct.mlx"},
            }
            for name, deps in dependencies.items():
                home = work / name
                order = r.Manager(home, [str(repo)]).install([name])
                needed = {name, *deps}
                check(set(order) == needed and order[-1] == name, f"{name} 安装顺序或依赖不符 {order}")
                check({p.name for p in (home / "Packages").iterdir()} == needed and whole(home),
                      f"{name} 出现无关包或损坏的包")
                groups[name] = order
            # Check the entire public catalogue against actual installed receipts.
            all_home = work / "all"
            manager = r.Manager(all_home, [str(repo)])
            installed_names = manager.install(sorted(rows))
            check(set(installed_names) == set(rows) and whole(all_home), "整仓安装校验失败")
            receipts = [json.loads(p.read_bytes()) for p in (all_home / "Packages").glob("*/*/package.json")]
            check(len(rows) == len(receipts) and {r["name"]:r["digest"] for r in receipts}
                  == {name:info["digest"] for name,info in rows.items()}, "安装后的整包摘要不符")
            check(not manager.install(sorted(rows)), "重复安装整仓产生了额外下载")
            check(not any((all_home / "Downloads").iterdir()), "整仓安装留下临时文件")
            # The provider choice is a catalogue policy, never an installed
            # package dependency. Check all declarations in the delivered CTIs.
            for path in sorted((all_home / "Packages").glob("*/*/package.json")):
                receipt = json.loads(path.read_bytes())
                name = receipt["name"]
                entry = rows[name]
                latest = json.loads((repo / "packages" / (name + ".json")).read_bytes())["releases"][0]
                spec, _ = r.read_archive(path.parent / (name + ".cti"))
                check(all(entry[key] == latest[key] == spec.get(key, []) for key in ("requires", "uses", "services"))
                      and entry["installWith"] == latest["installWith"] and "installWith" not in spec and
                      "installWith" not in receipt and receipt["requires"] == entry["requires"],
                      f"{name} 的仓库、包清单和收据不符")
            # One plugin brings what it needs, in order, and nothing else.
            home, good = work / "a", start(repo)
            m = r.Manager(home, [good])
            order = m.install(["ct.edit"])
            check(order[-1] == "ct.edit" and set(order) == {"ct.edit", *rows["ct.edit"]["requires"]}, f"依赖不对：{order}")
            check(whole(home) and not list((home / "Downloads").iterdir()), "内容不对或留下了临时文件")
            check(m.install(["ct.edit"]) == [], "已装的包又装了一次")

            # Interrupt both mutable JSON documents and immutable objects. A fresh
            # copy of each document must arrive before it is parsed. Objects resume.
            offsets = {}

            def cut_first(path, start):
                attempts = offsets.setdefault(path, [])
                attempts.append(start)
                if len(attempts) == 1:
                    return min(65536, (repo / path).stat().st_size - 1) if path.endswith(".json") else 65536

            home, shaky = work / "b", start(repo, cutoff=cut_first)
            m = r.Manager(home, [shaky])
            order = m.install(["ct.subtitle"])
            check(set(order) == {"ct.media", "ct.speech.asr", "ct.mlx", "ct.subtitle"} and whole(home),
                  f"掉线后字幕安装的依赖或内容不对 {order}")
            need = sum(rows[n.parent.parent.name]["bytes"] for n in (home / "Packages").glob("*/*/package.json"))
            check(m.fetched <= need * 1.1, f"续传重复下载了 {m.fetched - need} 字节")
            documents = {path: starts for path, starts in offsets.items() if path.endswith(".json")}
            check(set(documents) == {"index.json", *(f"packages/{name}.json" for name in order)}
                  and all(starts == [0, 0] for starts in documents.values()), f"元数据没有从头重取 {documents}")
            resumed = [starts for path, starts in offsets.items() if path.startswith("objects/") and len(starts) > 1]
            check(resumed and all(starts == [0, 65536] for starts in resumed), f"对象续传位置不符 {resumed}")

            # A complete malformed catalogue is a data error, not a connection failure.
            attempts = {}
            invalid = work / "invalid"
            for case, raw, limit, message in (
                ("interrupted", b'{"format":"cutrans.repository/2","serial":1,"packages":[]}'.ljust(70000),
                 65536, "传输连续中断 3 次"),
                ("malformed", b'{"format":', None, "索引 JSON 格式错误"),
                ("invalid", r.encode(dict(index, serial=False)), None, "仓库格式不符"),
            ):
                attempts[case] = []

                def cutoff(path, start, case=case, limit=limit):
                    attempts[case].append(start)
                    return limit

                r.write(invalid / case / "index.json", raw)
                source = start(invalid / case, cutoff=cutoff)
                broken_home = work / ("refused-" + case)
                refused(case, lambda: r.Manager(broken_home, [source]).install(["ct.media"]), message)
                check(attempts[case] == ([0] * 3 if limit else [0]) and not broken_home.exists(),
                      f"{case} 重试次数或安装状态不符 {attempts[case]}")

            # One source holds a damaged object. The other one helps out.
            victim = json.loads((repo / "packages/ct.mixer.json").read_bytes())["releases"][0]["files"][0]["parts"][0]["object"]
            broken = start(repo, bad=(victim,))
            refused("唯一的源坏了", lambda: r.Manager(work / "c", [broken]).install(["ct.mixer"]), "下载失败")
            check(not installed(work / "c", "ct.mixer"), "坏的包被装上了")
            r.Manager(work / "c", [broken, good]).install(["ct.mixer"])
            check(whole(work / "c") and installed(work / "c", "ct.mixer"), "没有换到好的源")
            refused("全部断网", lambda: r.Manager(work / "d", ["http://127.0.0.1:9"]).install(["ct.edit"]), "连不上")
            r.Manager(work / "d", ["http://127.0.0.1:9", good]).install(["ct.media"])
            check(installed(work / "d", "ct.media"), "第一个源连不上时没有用第二个")

            # The speech package now obtains the large MLX files from its
            # dependency. Update only that dependency, keeping both versions.
            newer = clone("newer")
            seed = work / "seed"
            order = r.Manager(seed, [str(repo)]).install(["ct.speech.asr"])
            check(order == ["ct.mlx", "ct.speech.asr"], f"语音包安装顺序不符 {order}")
            speech = installed(seed, "ct.speech.asr")
            old = installed(seed, "ct.mlx")[0].parent
            files = work / "files"
            shutil.copytree(old / "files", files)
            attached = sum(p.stat().st_size for p in files.rglob("*") if p.is_file())
            archive = json.loads((old / "ct.mlx.cti").read_bytes())
            manifest = json.loads(archive["manifest"])
            manifest["description"] += "第二版。"
            text = json.dumps(manifest, ensure_ascii=False)
            import base64
            archive.update(manifest=text, sha256=r.sha(text.encode() + b"\0" + base64.b64decode(archive["bitcode"])))
            (work / "p").mkdir()
            (work / "p/ct.mlx.cti").write_text(json.dumps(archive))
            changed = publish_archives(newer, [work / "p/ct.mlx.cti"], attachments={"ct.mlx": files})
            check(changed == ["ct.mlx"], f"只应发布新版计算库 {changed}")
            check(r.load(newer)["serial"] == index["serial"] + 1, "目录序号没有前进")
            m = r.Manager(seed, [start(newer)])
            check(m.install(["ct.speech.asr"]) == ["ct.mlx"] and installed(seed, "ct.speech.asr") == speech,
                  "语音包不应随依赖重新安装")
            check(len(installed(seed, "ct.mlx")) == 2 and whole(seed), "新旧两版应当并存")
            check(m.fetched < 1 << 20 and m.reused == attached > 200 << 20,
                  f"下载 {m.fetched} 字节，复用 {m.reused} 字节，应复用 {attached} 字节")
            # A work that names the old release still gets exactly that one.
            m = r.Manager(work / "e", [start(newer)])
            m.install(["ct.mlx@" + rows["ct.mlx"]["digest"]])
            note = json.loads(installed(work / "e", "ct.mlx")[0].read_bytes())
            check(note["release"] == 1 and note["digest"] == rows["ct.mlx"]["digest"], "没有取到作品锁定的那一版")
            # A mirror that lags behind does not hide the new catalogue.
            check(r.Manager(work / "e", [good, str(newer)]).index()["serial"] == index["serial"] + 1, "过期的镜像占了上风")

            # Killed at a random moment, then asked again.
            for k in range(6):
                home = work / f"kill{k}"
                command = [sys.executable, "-B", str(ROOT / "tools/plugins/repository_cli.py"), "get", str(home), "ct.mixer", "ct.singing", "--source", start(repo, slow=3)]
                p = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                time.sleep(.15 + .12 * k)
                p.kill(), p.wait()
                check(whole(home) if home.exists() else True, "被杀后留下了不完整的包")
                r.Manager(home, [good]).install(["ct.mixer", "ct.singing"])
                check(whole(home) and installed(home, "ct.singing") and installed(home, "ct.mixer"), "重来之后仍不完整")

            # Nothing in a catalogue may leave its own folder.
            evil = clone("evil")
            path = evil / "packages/ct.media.json"
            details = json.loads(path.read_bytes())
            details["releases"][0]["files"][0]["path"] = "../../outside.cti"
            r.write(path, r.encode(details))
            bad = r.load(evil)
            for row in bad["packages"]:
                if row["name"] == "ct.media":
                    row["details"] = r.sha(path.read_bytes())
            r.write(evil / "index.json", r.encode(bad))
            refused("越界路径", lambda: r.Manager(work / "f", [str(evil)]).install(["ct.media"]), "越界")
            check(not (work / "outside.cti").exists() and not (work / "f/outside.cti").exists(), "写到了外面")
            for short, full in {"hf:me/x": "https://huggingface.co/datasets/me/x/resolve/main", "ms:me/x": "https://www.modelscope.cn/datasets/me/x/resolve/master"}.items():
                check(r.Manager.address(short) == full, "源的简写不对")
        finally:
            for s in servers:
                s.shutdown()
    if "CUTRANS_PROOF_DIR" in os.environ:
        result = dict(checks=checks, installed=len(receipts), entries=groups,
                      index=r.sha((repo / "index.json").read_bytes()), verifiedAllReceipts=True,
                      metadataOffsets=documents, rejectedOffsets=attempts, resumedObjects=len(resumed))
        r.write(Path(os.environ["CUTRANS_PROOF_DIR"]) / "repository.json", r.encode(result))
    print(f"插件仓库通过，共 {checks} 项")


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
