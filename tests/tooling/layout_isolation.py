"""Check a one-package release against a separate, changing author workspace."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import release_layout as layout
from release_layout import factory, freeze, profile_root, repo


class LayoutIsolation(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"])
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.base = root / "release"
        self.folder = self.base / "Plugins"
        sdk, author = self.base / "SDK", root / "plugins"
        self.source = author / "src/demo/plugin.json"
        self.cti = self.folder / "demo.cti"
        self.schema = self.folder / "Schemas/demo/plugin.json"
        spec = dict(abi=49, name="demo", title="样例", formats={"demo.frame": {"present": "opaque"}})
        for path in (self.source, sdk / "deps/demo/plugin.json", self.schema):
            repo.write(path, factory.encoded(spec))
        # A declaration-only CTI needs no compiler or local installation.
        text = json.dumps(spec, sort_keys=True)
        digest = repo.sha(text.encode() + b"\0")
        repo.write(self.cti, repo.encode(dict(manifest=text, bitcode="", sha256=digest)))
        self.index = self.folder / "index.json"
        self.inputs = self.folder / "sources.json"
        self.index.write_bytes(factory.encoded({"demo": factory.inspect(self.cti, spec, factory.TARGET)}))
        self.inputs.write_bytes(factory.encoded(factory.snapshot(sdk, author)))
        repo.publish(self.base / "插件仓库", [(spec, digest, "any", "", [(self.cti.name, self.cti)])])
        profile_root.plugin(self.base, self.cti)
        for directory in ("plugins/dist", "dev/sources/main", "dev/users/main/Packages"):
            (root / directory).mkdir(parents=True)
        self.seal = dict(sdk=factory.tree(sdk), version="sample")
        for override in (patch.object(layout, "ROOT", root), patch.object(freeze, "release", self.base),
                         patch.object(factory, "FACTORY_COUNT", 1),
                         patch.multiple(layout, COMPOSITIONS=0, EDITOR_PACKAGES=0, COMPUTE_PACKAGES=0),
                         patch.object(freeze, "check_delivery", return_value=self.seal)):
            override.start()
            self.addCleanup(override.stop)

    def test_author_may_change_after_delivery(self):
        with patch.object(freeze, "verify", return_value=self.seal) as verify:
            layout.check(compare_sources=True)
            self.source.write_bytes(self.source.read_bytes() + b"\n")
            for mode in ("compare_sources", "initial"):
                with self.assertRaisesRegex(ValueError, "sources.json"):
                    layout.check(**{mode: True})
            self.assertEqual(verify.call_count, 3)
        self.source.unlink()
        with patch.object(freeze, "verify", side_effect=AssertionError("read live sources")):
            layout.check()
            freeze.check_delivery.assert_called_once_with(self.base)

    def test_reject_damaged_archive_records(self):
        cases = (
            (self.index, lambda x: x["demo"].update(sha256="f" * 64), "索引"),
            (self.index, lambda x: x["demo"].update(requires=["missing"]), "缺少依赖"),
            (self.cti, lambda x: x.update(sha256="0" * 64), "包内摘要"),
            (self.schema, lambda x: x.update(title="错名"), "Schema"),
            (self.inputs, lambda x: x.pop("sdk/deps/demo/plugin.json"), "所用 SDK"),
            (self.inputs, lambda x: x.update({"plugins/src/demo/plugin.json": "0" * 64}), "依赖来源"),
            (self.inputs, lambda x: x.update({"plugins/src/demo/plugin.zig": "a" * 64}), "Zig"),
            (self.inputs, lambda x: x.update({"plugins/shared/../other": "a" * 64}), "来源路径"),
        )
        for path, corrupt, reason in cases:
            with self.subTest(reason=reason):
                saved = path.read_bytes()
                data = factory.read(path)
                corrupt(data)
                try:
                    path.write_bytes(factory.encoded(data))
                    with self.assertRaisesRegex((ValueError, repo.Problem), reason):
                        layout.check()
                finally:
                    path.write_bytes(saved)

    def test_reject_extra_file(self):
        (self.folder / "extra.cti").write_bytes(self.cti.read_bytes())
        with self.assertRaisesRegex(ValueError, "extra.cti"):
            layout.check()

    def test_native_attachment_inputs(self):
        name = "ct.speech.gsv5"
        source = layout.ROOT / "plugins/native/voice.zig"
        repo.write(source, b"source")
        digest = freeze.sha(source)
        listing = self.base / "files/SHA256SUMS.txt"
        repo.write(listing, (f"{digest}  plugins/native/voice.zig\n{digest}  sdk/api/Call.zig\n"
                             f"{digest}  ./voice.dylib\n").encode())
        hashes = {"files/SHA256SUMS.txt": freeze.sha(listing), "files/voice.dylib": digest}
        sdk = {"api/Call.zig": digest}
        layout.native_inputs(name, self.base, hashes, sdk, True)
        source.unlink()
        layout.native_inputs(name, self.base, hashes, sdk, False)
        with self.assertRaisesRegex(ValueError, "本机库来源.*voice.zig"):
            layout.native_inputs(name, self.base, hashes, sdk, True)
        with self.assertRaisesRegex(ValueError, "编译所用 SDK.*Call.zig"):
            layout.native_inputs(name, self.base, hashes, {"api/Call.zig": "b"*64}, False)
        with self.assertRaisesRegex(ValueError, "本机库附件.*voice.dylib"):
            layout.native_inputs(name, self.base, {**hashes, "files/voice.dylib": "a"*64}, sdk, False)

    def test_reject_wrong_abi_even_when_digest_matches(self):
        spec = factory.read(self.source)
        for abi in (48, 49.0, "49"):
            with self.subTest(abi=abi):
                manifest = json.dumps(dict(spec, abi=abi), sort_keys=True)
                digest = repo.sha(manifest.encode() + b"\0")
                self.cti.write_bytes(repo.encode(dict(manifest=manifest, bitcode="", sha256=digest)))
                with self.assertRaisesRegex(repo.Problem, r"demo\.cti.*整数 ABI 49"):
                    layout.check()

    def test_reject_repacked_cti_with_matching_index(self):
        # The manifest and bitcode still verify, but the file on the shelf is different.
        self.cti.write_bytes(self.cti.read_bytes() + b"\n")
        index = factory.read(self.index)
        index["demo"]["sha256"] = freeze.sha(self.cti)
        self.index.write_bytes(factory.encoded(index))
        with self.assertRaisesRegex(ValueError, "demo 与已冻结的出厂归档有差异"):
            layout.check()


if __name__ == "__main__":
    unittest.main()
