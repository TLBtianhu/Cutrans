"""Exercise the author workflow on an exported kit, without contacting users or a repository."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from plugins import factory, plugin as author


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class PluginTest(unittest.TestCase):
    def setUp(self):
        task = tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"])
        self.addCleanup(task.cleanup)
        self.root = Path(task.name).resolve()
        self.author = self.root / "作者"
        self.sdk = self.author / "SDK"
        self.tool = self.author / "tools/plugins/plugin.py"
        self.env = dict(os.environ, CUTRANS_HOME=str(self.root / "user"), CUTRANS_SOURCE=str(self.root / "repo"))

    def call(self, *argv, fail=None, script=None):
        result = subprocess.run([sys.executable, "-B", script or self.tool, *argv],
                                cwd=self.root, env=self.env, capture_output=True, text=True)
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(result.returncode, 2 if fail else 0, result.stderr)
        if fail:
            self.assertIn(fail, result.stderr)
        self.assertFalse((self.root / "user").exists())
        self.assertFalse((self.root / "repo").exists())

    def export(self, *names):
        self.call("export", *names, "--out", self.author, script=ROOT / "tools/plugins/plugin.py")

    def test_isolation_and_ctis(self):
        self.export("ct.wavefx")
        expected = {"ct.wavefx": "aarch64-macos", "ct.wavefx.eq": "portable64",
                    "ct.wavefx.width": "portable64", "ct.media": "any"}
        self.assertEqual({p.name for p in (self.author / "src").iterdir()}, expected.keys())
        self.assertEqual(set(factory.tree(self.author / "shared")), {"effects/render.zig"})
        self.assertEqual(set(factory.tree(self.author / "tools")),
                         {"plugins/__init__.py", "plugins/factory.py", "plugins/plugin.py"})
        self.assertFalse((self.author / "dist").exists())
        self.assertEqual(factory.tree(self.sdk), factory.tree(author.default_sdk(ROOT / "plugins")))
        for name in ("api/Cutrans.h", "api/Cutrans.zig", "docs/Contract.md", "pack.py", "client.py"):
            self.assertTrue((self.sdk / name).is_file(), name)
        before = factory.snapshot(self.sdk, self.author)
        decoy = self.author / "dist/decoy/plugin.json"
        decoy.parent.mkdir(parents=True)
        decoy.write_text("not a package")
        (self.author / "plugin.json").write_text("not a package")
        self.call("build", "--all")
        self.call("check", "--all", "--plugins", self.author, "--sdk", self.sdk, script=ROOT / "tools/plugins/plugin.py")
        self.assertEqual(factory.snapshot(self.sdk, self.author), before)
        self.assertEqual(decoy.read_text(), "not a package")

        release = self.root / "Plugins"
        options = ("--sdk", self.sdk, "--plugins", self.author, "--out", release)
        self.call(*options, script=self.author / "tools/plugins/factory.py")
        index = factory.read(release / "index.json")
        self.assertEqual(index.keys(), expected.keys())
        for name, target in expected.items():
            path = self.author / "dist" / name / target
            report = factory.read(path / "build.json")
            self.assertEqual(report["target"], target)
            self.assertEqual(report["sha256"], digest(path / (name + ".cti")))
            self.assertEqual(report["sha256"], digest(release / (name + ".cti")))
        shared = self.author / "shared/effects/render.zig"
        shared.write_text(shared.read_text() + "\n// isolated edit\n")
        self.call("check", "ct.wavefx", fail="sources")
        self.call("check", "ct.wavefx.eq")
        self.call("build", "ct.wavefx")
        self.call("check", "--all")
        self.call(*options, "--check", script=self.author / "tools/plugins/factory.py", fail="sources.json")

    def test_required_sources(self):
        self.export("ct.mixer")
        self.assertTrue((self.author / "shared/mixer/platform/Apple.zig").is_file())
        self.assertTrue((self.author / "shared/tracks/Location.zig").is_file())
        self.assertFalse((self.author / "shared/speech").exists())
        media = self.author / "src/ct.media"
        if not (self.sdk / "deps/ct.media").exists():
            shutil.copytree(media, self.sdk / "deps/ct.media")
        media.rename(self.root / "removed")
        self.call("build", "ct.mixer", fail="缺少包 ct.media")
        (self.root / "removed").rename(media)
        path = media / "plugin.json"
        spec = factory.read(path)
        path.write_text(json.dumps(dict(spec, name="wrong")))
        self.call("build", "ct.mixer", fail="目录名 ct.media")
        path.write_text(json.dumps(dict(spec, requires=["ct.mixer"])))
        self.call("build", "ct.mixer", fail="循环依赖")
        self.call("build", "../ct.pan", fail="包名不正确")
        self.assertFalse((self.author / "dist").exists())

    def test_sample_assets_are_not_installed_packages(self):
        script = ROOT / "tools/plugins/speech_resources.py"
        samples = ROOT / "plugins/assets/ct.speech.samples"
        api = self.root / "Schemas/ct.speech.assets"
        api.mkdir(parents=True)
        spec = factory.read(ROOT / "plugins/src/ct.speech.assets/plugin.json")
        (api / "plugin.json").write_bytes(factory.encoded({k: spec[k] for k in factory.PUBLIC if k in spec}))
        dist = self.root / "dist"
        private = self.root / "private"
        private.mkdir()
        (private / "root.json").write_text('{"format":"cutrans.root/1"}')
        inputs = ("--speech-api", api, "--samples", samples)
        self.call(*inputs, "--root", private, script=script)
        installed, = (private / "Packages/ct.speech.samples").iterdir()
        self.call("--speech-api", api, "--samples", installed / "files", "--dist", dist,
                  fail="用户数据目录", script=script)
        self.call(*inputs, "--dist", dist, "--models", samples, fail="只能配合", script=script)
        self.call(*inputs, "--dist", dist, "--root", private, fail="--root", script=script)
        self.assertFalse(dist.exists())
        self.call(*inputs, "--dist", dist, script=script)
        path = dist / "ct.speech.samples/any"
        record = factory.read(path / "build.json")
        self.assertEqual(record["requires"], ["ct.speech.assets"])
        self.assertEqual(record["target"], "any")
        self.assertEqual(record["sha256"], digest(installed / "ct.speech.samples.cti"))
        self.assertEqual(factory.tree(path / "files"), factory.tree(samples))
        self.assertEqual(factory.tree(path / "files"), factory.tree(installed / "files"))
        self.assertEqual(set(factory.tree(path)), {"build.json", "ct.speech.samples.cti", *record["files"]})

    def test_attachments_and_rebuild(self):
        self.export("ct.pan")
        self.call("build", "ct.pan")
        dist = self.author / "dist/ct.pan/portable64"
        archive = dist / "ct.pan.cti"
        before = digest(archive)
        assets = self.root / "external"
        assets.mkdir()
        resource = assets / "probe.dat"
        resource.write_bytes(b"attached")
        self.call("attach", "ct.pan", "--files", assets)
        self.call("build", "ct.pan")
        self.assertEqual(before, digest(archive))
        self.assertEqual(factory.read(dist / "build.json")["files"], {"files/probe.dat": digest(resource)})
        copy = dist / "files/probe.dat"
        copy.write_bytes(b"modified")
        self.call("check", "ct.pan", fail="files")
        self.call("build", "ct.pan", fail="附件已更改")
        self.assertEqual(copy.read_bytes(), b"modified")
        self.assertEqual(resource.read_bytes(), b"attached")
        copy.write_bytes(resource.read_bytes())
        archive.write_bytes(archive.read_bytes() + b" ")
        self.call("check", "ct.pan", fail="sha256")


if __name__ == "__main__":
    unittest.main(verbosity=2)
