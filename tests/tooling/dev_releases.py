"""Read-only release review, on small disposable fixtures. No build or cleanup command."""
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[2] / "tools"
# Keep the sibling test modules discoverable after loading the CLI helpers.
with patch.object(sys, "path", [str(TOOLS), *sys.path]):
    from plugins import profile_root, repository_cli as repo


def put(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode())
    return path


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=os.getenv("CUTRANS_SCRATCH_DIR"))
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        tools = self.root / "tools"
        for name in ("maintenance/__init__.py", "maintenance/version.py", "maintenance/dev_releases.py",
                     "plugins/__init__.py", "plugins/repository_cli.py",
                     "plugins/publish.py", "plugins/profile_root.py", "plugins/studio_user.py"):
            (tools / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(TOOLS / name, tools / name)
        self.old = self.release("0.39", 90, historical=True)
        self.current = self.release("0.46", 109, active=True)

    def release(self, version, number, *, active=False, historical=False):
        # Existing bundles remain under out, while new deliveries use out/releases.
        folder = "out" if historical else "out/releases"
        name = f"{folder}/Cutrans {version} · 构建 {number}"
        info = plistlib.dumps(dict(CFBundleShortVersionString=version + ".0",
                                   CFBundleDisplayName="Cutrans " + version, CFBundleVersion=str(number)))
        app = self.root / name / f"Cutrans {version}.app/Contents"
        put(app / "Info.plist", info)
        put(app / "MacOS/cutrans", "not executed").chmod(0o755)
        if active:
            put(self.root / "src/host/version.zig",
                f'pub const build = {number};\npub const version = "{version}.0";\n')
        return name

    def call(self, *args, code=0):
        def snapshot():
            return {p.relative_to(self.root): p.lstat().st_mtime_ns for p in self.root.rglob("*")}
        before = snapshot()
        result = subprocess.run([sys.executable, "-B", self.root / "tools/maintenance/dev_releases.py", *args],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(before, snapshot())
        self.assertEqual(result.returncode, code, result)
        self.assertNotIn("Traceback", result.stderr)
        return result.stdout + result.stderr

    def test_current_source_and_separate_disk_images(self):
        put(self.root / "src/platform/macos/Info.plist", b"obsolete stub")
        put(self.root / (self.current + ".dmg"), "signed elsewhere")
        put(self.root / (self.old + ".dmg"), "keep for review")
        review = json.loads(self.call("--json"))
        self.assertEqual(review["current"], self.current)
        self.assertEqual(review["releases"][self.current]["state"], "现役")
        self.assertIn(".dmg", self.call("--check", self.old, code=1))
        put(self.root / "out/releases/Cutrans 0.40 · 构建 99.dmg", "no corresponding app")
        self.assertIn("未核实安装镜像", self.call("--summary", code=2))
        put(self.root / "src/host/version.zig", "pub const build = 0;")
        self.assertIn("未能唯一确定", self.call("--summary", code=2))

    def test_switch_and_recheck(self):
        start = put(self.root / "out/works/作品/打开.command", f'exe="../../{self.old[4:]}/Cutrans 0.39.app"')
        self.assertIn("out/works/作品/打开.command", self.call("--check", self.old, code=1))
        start.write_text('exe="../../Cutrans 0.39 · 构建 999/Cutrans 0.39.app"')
        self.assertIn("未核实", self.call("--check", self.old, code=1))
        start.write_text(f'exe="../../{self.current[4:]}/Cutrans 0.46.app"')
        self.assertIn("复核候选", self.call("--check", self.old))
        self.assertIn("现役", self.call("--check", self.current, code=1))
        self.call("--check", "../out", code=1)
        self.call("--check", self.release("0.47", 109), code=1)

    def test_lower_build_with_newer_version_is_not_a_candidate(self):
        self.call("--check", self.release("0.47", 89), code=1)
        earlier = self.release("0.46", 102)
        self.assertIn("复核候选", self.call("--check", earlier))
        app = self.root / earlier / "Cutrans 0.46.app/Contents/Info.plist"
        info = plistlib.loads(app.read_bytes())
        info["CFBundleShortVersionString"] = "0.46.1"
        app.write_bytes(plistlib.dumps(info))
        self.call("--check", earlier, code=1)

    def test_current_requires_release_directory(self):
        moved = self.root / "out" / Path(self.current).name
        (self.root / self.current).rename(moved)
        report = json.loads(self.call("--json", code=2))
        self.assertEqual(report["current"], self.current)
        self.assertNotIn(self.current, report["releases"])
        self.assertFalse(any(row["state"] in ("现役", "复核候选") for row in report["releases"].values()))

    def test_nested_work_and_bundle_entries(self):
        work = "out/works/急性恋愛中毒 · 构建 109"
        put(self.root / work / "作品环境/environment.json", "{}")
        put(self.root / work / "打开.command", f'exe="../../{self.current[4:]}/Cutrans 0.46.app"')
        put(self.root / self.current / "启动.command", f'exe="{self.current}/Cutrans 0.46.app"')
        put(self.root / self.current / "SDK/tests/example.py", f'host = "{self.old}"')
        report = json.loads(self.call("--json"))
        self.assertEqual(report["retained"], [work])
        self.assertEqual(report["releases"][self.current]["entries"], [work + "/打开.command"])
        self.assertEqual(report["releases"][self.old]["state"], "复核候选")

    def test_documentation_and_embedded_material(self):
        put(self.root / "out/灯光/README.md", "使用构建 90 的公开 SDK")
        result = json.loads(self.call("--json"))
        self.assertEqual(result["releases"][self.old]["hints"], ["out/灯光/README.md"])
        self.assertEqual(result["releases"][self.old]["state"], "待核对")
        samples = self.release("0.38", 89, historical=True)
        put(self.root / samples / "采样乐器/音源.wav", "sample")
        self.assertIn("采样乐器", self.call("--check", samples, code=1))

    def test_invalid_identity_and_links(self):
        link = self.root / "out/作品"
        link.symlink_to(self.old[4:])
        self.assertIn("out/作品", self.call("--check", self.old, code=1))
        put(self.root / self.current / "Cutrans 0.46.app/Contents/Info.plist", b"invalid")
        self.assertIn("未核实", self.call("--summary", code=2))

    def test_unknown_and_historical_material_remain_unparsed(self):
        put(self.root / self.old / "Plugins/index.json", "historical record")
        put(self.root / "artifacts/unknown", "historical record")
        put(self.root / "out/Cutrans Data · 构建 90/root.json", "not a current profile")
        put(self.root / "out/Cutrans 0.38 · 演示/readme.md", "demo")
        report = json.loads(self.call("--json"))
        self.assertEqual(report["retained"], ["artifacts", "out/Cutrans 0.38 · 演示", "out/Cutrans Data · 构建 90"])
        self.assertEqual(report["releases"][self.old]["state"], "待核对")
        self.call("--check", "artifacts", code=1)
        self.call("--check", "out/Cutrans Data · 构建 90", code=1)

    def test_missing_historical_references_block_candidates(self):
        target = "out/Cutrans 0.38 · 构建 89"
        put(self.root / "out/旧实验/test.py", f'host = "{target}"')
        (self.root / "out/旧实验/程序").symlink_to("../" + target[4:])
        report = json.loads(self.call("--json"))
        self.assertEqual(report["unresolved"], {target: ["out/旧实验/test.py", "out/旧实验/程序"]})
        self.assertIn("保留所有版本", self.call("--check", self.old, code=1))
        put(self.root / "out/旧实验/run.sh", "out/Cutrans 0.39 · 构建 89")
        self.assertIn("指向未核实", self.call("--summary", code=2))

    def test_current_launcher_cannot_point_at_missing_history(self):
        put(self.root / self.current / "run.sh", "out/Cutrans 0.38 · 构建 89")
        report = json.loads(self.call("--json", code=2))
        self.assertFalse(report["unresolved"])
        self.assertIn("指向未核实", report["issues"][0])
        self.assertEqual(report["releases"][self.old]["state"], "待核对")
        put(self.root / self.current / "run.sh", "dev/users/studio")
        report = json.loads(self.call("--json", code=2))
        self.assertEqual(report["archived"]["dev/users/studio"]["entries"], [self.current + "/run.sh"])
        self.assertIn("指向历史目录", report["issues"][0])
        self.assertEqual(report["releases"][self.old]["state"], "待核对")

    def test_archives_are_separate_and_always_block_candidates(self):
        self.publish(self.build(), self.root / "dev/sources/main")
        profile_root.new(self.root / "dev/users/main")
        put(self.root / "dev/sources/local/index.json", "historical format")
        put(self.root / "dev/users/studio/root.json", "historical format")
        put(self.root / "out/旧作品/启动.sh", "dev/sources/local dev/users/studio/Packages")
        put(self.root / self.current / "run.sh", "dev/sources/local-test dev/users/studio2")
        report = json.loads(self.call("--json"))
        self.assertEqual(set(report["artifacts"]), {"plugins/dist", "dev/sources/main", "dev/users/main"})
        self.assertEqual(set(report["archived"]), {"dev/sources/local", "dev/users/studio"})
        for row in report["archived"].values():
            self.assertNotIn("pinned", row)
            self.assertEqual(row["entries"], ["out/旧作品/启动.sh"])
        self.assertFalse(report["issues"])
        self.assertIn("保留所有版本", self.call("--summary"))
        self.assertEqual(report["releases"][self.old]["state"], "待核对")
        self.call("--check", self.old, code=1)
        put(self.root / self.current / "run.sh", "dev/users/studio")
        self.assertIn("指向历史目录", self.call("--summary", code=2))
        put(self.root / "dev/sources/main/index.json", "{")
        put(self.root / "dev/users/local/root.json", "not an archive")
        put(self.root / "dev/sources/studio/index.json", "not an archive")
        report = json.loads(self.call("--json", code=2))
        for key in ("dev/sources/main", "dev/users/local", "dev/sources/studio"):
            self.assertIn("error", report["artifacts"][key])

    def test_archive_path_must_still_be_independent(self):
        user = self.root / "dev/users/studio"
        user.parent.mkdir(parents=True)
        user.symlink_to(self.root / self.current)
        source = self.root / "dev/sources/local"
        source.mkdir(parents=True)
        (source / "index.json").symlink_to(self.root / "missing")
        report = json.loads(self.call("--json", code=2))
        self.assertFalse(report["archived"])
        for key in ("dev/sources/local", "dev/users/studio"):
            self.assertIn("error", report["artifacts"][key])
        (source / "index.json").unlink()
        os.link(put(self.root / "outside", "external"), source / "index.json")
        self.assertIn("不跟随链接", self.call("--summary", code=2))

    def test_other_abi_in_main_is_an_error_even_with_archives_present(self):
        source = self.root / "dev/sources/main"
        user = self.root / "dev/users/main"
        archive = self.build()
        profile_root.new(user)
        profile_root.plugin(user, archive)
        self.publish(archive, source)
        put(self.root / "dev/sources/local/index.json", "preserved")
        put(self.root / "dev/users/studio/root.json", "preserved")
        # A working published and installed package becomes incompatible
        # when the active CLI requires a different ABI.
        cli = self.root / "tools/plugins/repository_cli.py"
        cli.write_text(cli.read_text().replace(f"ABI = {repo.ABI}", f"ABI = {repo.ABI + 1}"))
        report = json.loads(self.call("--json", code=2))
        for key in ("dev/sources/main", "dev/users/main", "plugins/dist"):
            self.assertIn(f"需要整数 ABI {repo.ABI + 1}", report["artifacts"][key]["error"])
        self.assertEqual(len(report["archived"]), 2)
        self.assertEqual(len(report["issues"]), 3)

    def build(self, title="样例", requires=()):
        manifest = json.dumps(dict(abi=repo.ABI, name="example", title=title, requires=list(requires)))
        body = repo.encode(dict(manifest=manifest, bitcode="", sha256=repo.sha(manifest.encode() + b"\0")))
        folder = self.root / "plugins/dist/example/any"
        record = dict(name="example", target="any", sha256=repo.sha(body), requires=list(requires),
                      services=[], uses=[], installWith={}, files={})
        put(folder / "build.json", repo.encode(record))
        return put(folder / "example.cti", body)

    def publish(self, source, path):
        manifest, archive = repo.read_archive(source)
        repo.publish(path, [(manifest, archive["sha256"], "any", "", [(source.name, source)])])

    def test_independent_author_repository_and_user(self):
        user = self.root / "dev/users/main"
        source = self.root / "dev/sources/main"
        profile_root.new(user)
        profile_root.plugin(user, self.build("已安装"))
        self.publish(self.build("已发布"), source)
        archive = self.build("作者新版本")
        put(self.root / "out/示范/demo.sh", "python3 launch.py dev/users/main dev/sources/main")
        rows = json.loads(self.call("--json"))["artifacts"]
        self.assertEqual({k: v["pinned"] for k, v in rows.items()},
                         {"plugins/dist": 1, "dev/sources/main": 1, "dev/users/main": 1})
        self.assertEqual(rows["dev/users/main"]["entries"], ["out/示范/demo.sh"])
        self.assertIn("复核候选", self.call("--check", self.old))
        archive.write_text("changed")
        self.assertIn("example.cti", self.call("--check", self.old, code=2))

    def test_user_and_repository_dependency_checks(self):
        user = self.root / "dev/users/test"
        profile_root.new(user)
        archive = self.build(requires=["missing"])
        profile_root.plugin(user, archive)
        self.assertIn("缺少依赖", self.call("--summary", code=2))
        self.publish(archive, self.root / "dev/sources/main")
        self.assertIn("仓库缺少依赖", self.call("--summary", code=2))

    def current_snapshot(self):
        folder = self.root / self.current
        archive = self.build()
        record = json.loads((archive.parent / "build.json").read_bytes())
        put(folder / "Plugins/index.json", repo.encode({"example": record}))
        put(folder / "Plugins" / archive.name, archive.read_bytes())
        self.publish(archive, folder / "插件仓库")
        profile_root.plugin(folder, archive)
        put(folder / "frozen.json", repo.encode(dict(version="Cutrans 0.46.0 (109)")))
        return folder

    def test_current_release_snapshot(self):
        folder = self.current_snapshot()
        frozen = folder / "frozen.json"
        report = json.loads(self.call("--json"))
        for path in ("Plugins", "Packages", "插件仓库"):
            self.assertEqual(report["artifacts"][self.current + "/" + path]["pinned"], 1)
        frozen.write_bytes(repo.encode(dict(version="Cutrans 0.46.0 (102)")))
        self.assertIn("冻结记录", self.call("--summary", code=2))
        frozen.write_bytes(repo.encode(dict(version="Cutrans 0.46.0 (109)")))
        next((folder / "Packages").rglob("package.json")).write_text("changed")
        self.assertIn("Packages", self.call("--check", self.old, code=2))

    def test_independent_failures_do_not_hide_other_stores_or_allow_cleanup(self):
        self.current_snapshot()
        self.assertIn("复核候选", self.call("--check", self.old))
        put(self.root / "dev/sources/broken/index.json", "{")
        bad = self.root / "dev/users/broken"
        profile_root.new(bad)
        profile_root.plugin(bad, self.build(requires=["missing"]))
        self.publish(self.build(), self.root / "dev/sources/valid")
        profile_root.new(self.root / "dev/users/valid")
        put(self.root / "out/作品/start.sh", "dev/sources/broken dev/users/valid")
        report = json.loads(self.call("--json", code=2))
        rows = report["artifacts"]
        self.assertEqual({k: v["pinned"] for k, v in rows.items() if "pinned" in v},
                         {"plugins/dist": 1, "dev/sources/valid": 1, "dev/users/valid": 0,
                          self.current + "/Packages": 1, self.current + "/插件仓库": 1,
                          self.current + "/Plugins": 1})
        self.assertEqual(len(report["issues"]), 2)
        for key in ("dev/sources/broken", "dev/users/broken"):
            self.assertNotIn("pinned", rows[key])
            self.assertTrue(rows[key]["error"])
            self.assertTrue(any(issue.startswith(key) for issue in report["issues"]))
        self.assertEqual(rows["dev/sources/broken"]["entries"], ["out/作品/start.sh"])
        self.assertEqual(rows["dev/users/valid"]["entries"], ["out/作品/start.sh"])
        self.assertEqual(report["releases"][self.current]["state"], "现役")
        self.assertEqual(report["releases"][self.old]["state"], "待核对")
        self.assertIn("缺少依赖", self.call("--check", self.old, code=2))

    def test_invalid_parent_and_missing_receipt_leave_other_stores_visible(self):
        folder = self.current_snapshot()
        put(self.root / "dev/sources", "not a directory")
        profile_root.new(self.root / "dev/users/empty")
        (folder / "插件仓库/packages/example.json").unlink()
        (folder / "Plugins/index.json").write_text("[]")
        report = json.loads(self.call("--json", code=2))
        rows = report["artifacts"]
        self.assertEqual({k for k, v in rows.items() if "error" in v},
                         {"dev/sources", self.current + "/插件仓库", self.current + "/Plugins"})
        self.assertEqual(rows["dev/users/empty"]["pinned"], 0)
        self.assertEqual(rows[self.current + "/Packages"]["pinned"], 1)
        self.assertEqual(report["releases"][self.old]["state"], "待核对")

    def test_unknown_symlink_in_store(self):
        path = self.root / "dev/sources/main"
        path.parent.mkdir(parents=True)
        path.symlink_to(self.root / self.current)
        put(path.parent / ".DS_Store", "ignored Finder metadata")
        self.publish(self.build(), path.parent / "valid")
        self.assertIn("dev/sources/main", self.call("--summary", code=2))
        rows = json.loads(self.call("--json", code=2))["artifacts"]
        self.assertNotIn("dev/sources/.DS_Store", rows)
        self.assertIn("error", rows["dev/sources/main"])
        self.assertEqual(rows["dev/sources/valid"]["pinned"], 1)


if __name__ == "__main__":
    unittest.main()
