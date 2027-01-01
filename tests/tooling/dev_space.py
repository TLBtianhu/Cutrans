"""Exercise actual policy decisions against tiny disposable caches."""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("space_policy", Path(__file__).resolve().parents[2] / "tools/dev_space.py")
disk = importlib.util.module_from_spec(spec)
spec.loader.exec_module(disk)

MIB = 1024 ** 2


def put(path, size=4096, age=1):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    os.utime(path, (age, age))
    return path


class Policy(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=os.getenv("CUTRANS_SCRATCH_DIR"))
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.cache = self.root / ".zig-cache"
        self.objects = self.cache / "o"
        self.guard = [put(self.root / name) for name in (
            "artifacts/plugins/21/current.json", "out/Cutrans 0.20 · 构建 51/old",
            ".local/task-records/task/proof/report.md", "zig-out/bin/cutrans",
            ".cache/zig/o/shared.o", "zig-pkg/dep/file", ".zig-cache/p/pkg.tar.gz")]
        self.addCleanup(self.assert_protected)
        self.policy = patch.multiple(disk, HIGH=5*MIB, TARGET=2*MIB, RESERVE=6*MIB,
                                     idle=lambda _: True, available=lambda _: 100*MIB)
        self.policy.start()
        self.addCleanup(self.policy.stop)

    def assert_protected(self):
        for path in self.guard:
            self.assertEqual(path.read_bytes(), b"x" * 4096)

    def output(self, n, size=MIB, name="kernel.ll"):
        return put(self.objects / f"{n:032x}" / name, size, n)

    def test_pre_and_post(self):
        old = self.output(1, 5*MIB)
        new = self.output(2, name="cti/draw.cti")
        idx = put(self.cache / "h" / ("e" * 32))
        with disk.building(self.root):
            self.assertFalse(old.exists())
            self.assertFalse(idx.exists())
            self.assertTrue(new.exists())
            latest = self.output(3, name="formats/track.ctp")
            self.output(0, 5*MIB)
            self.assertFalse(disk.maintain(self.root))
        self.assertTrue(latest.exists())
        self.assertLessEqual(disk.usage(self.root), 2*MIB)

    def test_low_space_reclaim_and_recheck(self):
        stale = self.output(1, MIB)
        with patch.object(disk, "available", lambda _: 6*MIB - (MIB if stale.exists() else 0)):
            with disk.building(self.root):
                self.assertFalse(stale.exists())
        with patch.object(disk, "available", return_value=0):
            with self.assertRaisesRegex(ValueError, "暂停新构建"):
                with disk.building(self.root):
                    self.fail("must not invoke the compiler")
            with disk.building(self.root, verification=True):
                self.assertFalse(disk.maintain(self.root))
                with self.assertRaisesRegex(ValueError, "暂停新构建"):
                    with disk.building(self.root):
                        self.fail("a nested build must not skip the guard")

    def test_cross_process_and_busy(self):
        old = self.output(1, 6*MIB)
        with disk.lease(self.root) as fd:
            child = subprocess.run([sys.executable, "-B", "-c",
                "import sys; from pathlib import Path; import dev_space as d; "
                "sys.exit(int(d.maintain(Path(sys.argv[1]))))", self.root],
                cwd=Path(disk.__file__).parent, pass_fds=(fd,), timeout=5)
            self.assertEqual(child.returncode, 0)
        with patch.object(disk, "idle", return_value=False):
            disk.maintain(self.root)
            self.assertTrue(old.exists())
        disk.maintain(self.root)
        self.assertFalse(old.exists())

    def test_unrecognized_and_pinned(self):
        user = self.output(1, name="work.cut")
        peer = self.output(1, name="also.bc")
        host = self.output(2, name="cutrans")
        put(self.root / ".local/tasks/demo/build/build-check/bin/cutrans")
        src = self.output(3, name="my.zig")
        link = self.objects / ("a"*32) / "linked.o"
        link.parent.mkdir()
        link.symlink_to(self.guard[0])
        hard = self.objects / ("b"*32) / "linked.o"
        hard.parent.mkdir()
        os.link(self.guard[0], hard)
        good = self.output(4, 6*MIB)
        disk.maintain(self.root)
        self.assertFalse(good.exists())
        for f in (user, peer, host, src, link, hard):
            self.assertTrue(f.exists(), f)

    def test_symlinked_parents_and_changed_entries(self):
        other = self.root / "out"
        self.objects.symlink_to(other, target_is_directory=True)
        with patch.object(disk, "HIGH", 0), self.assertRaises(ValueError):
            disk.maintain(self.root)
        self.objects.unlink()
        item = self.output(1, 6*MIB)
        def replaced(_):
            item.write_text("replaced")
            return True
        with patch.object(disk, "idle", replaced), self.assertRaisesRegex(ValueError, "变动"):
            disk.maintain(self.root)
        self.assertEqual(item.read_text(), "replaced")


if __name__ == "__main__":
    unittest.main(verbosity=2)
