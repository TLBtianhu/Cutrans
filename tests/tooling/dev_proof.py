"""Exercise evidence and disposable sessions in an isolated fake checkout.

    python3 -B tests/tooling/dev_proof.py
"""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = """import os
from pathlib import Path
s = Path(os.environ['CUTRANS_SCRATCH_DIR'])
p = Path(os.environ['CUTRANS_PROOF_DIR'])
assert s.parent.name == p.parent.name == 'demo'
assert s == Path.cwd() / '.local/tasks/demo/scratch'
assert p == Path.cwd() / '.local/task-records/demo/proof'
"""


class Proof(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="cutrans-proof-", dir=os.getenv("CUTRANS_SCRATCH_DIR"))
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        (self.root / "tools").mkdir()
        for file in (ROOT / "tools").glob("dev*.py"):
            shutil.copy2(file, self.root / "tools")
        (self.root / "tools/maintenance").mkdir()
        for name in ("__init__.py", "version.py"):
            shutil.copy2(ROOT / "tools/maintenance" / name, self.root / "tools/maintenance")
        (self.root / "src/host").mkdir(parents=True)
        (self.root / "src/host/version.zig").write_text('pub const version = "0.49.0";\npub const build = 116;\n')
        self.env = dict(PATH=os.defpath + ":/usr/sbin", HOME=str(self.root), TMPDIR=str(self.root))
        self.task = self.root / ".local/tasks/demo"
        self.scratch = self.task / "scratch"
        self.proof = self.root / ".local/task-records/demo/proof"
        self.call("start", "demo")

    def call(self, *args, ok=True):
        cmd = (sys.executable, "-B", "tools/dev_task.py", *args)
        result = subprocess.run(cmd, env=self.env, cwd=self.root, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, timeout=20)
        self.assertEqual(result.returncode == 0, ok, result.stdout)
        self.assertNotIn("Traceback", result.stdout)
        return result.stdout

    def script(self, body, finish=False, ok=True):
        action = ("finish", "demo", "--merged") if finish else ("run", "demo")
        return self.call(*action, "--", sys.executable, "-B", "-c", SCRIPT + body, ok=ok)

    def test_session_retry_and_release(self):
        self.script("""
for name in ('profile/Packages/sample/sample.cti', 'profile/Packages/sample/package.json', 'profile/Views/work.view',
             'project/Compositions/1.cut', 'project/environment.json', 'project/Assets/1.ctdata',
             'requests.jsonl', 'test.wav', 'compiler.zip', 'Cutrans 0.49.app/Contents/MacOS/cutrans-headless',
             'Cutrans 0.49.app/Contents/Resources/Runtime/libcutrans-llvm.dylib'):
    file = s / name
    file.parent.mkdir(exist_ok=True, parents=True)
    file.write_text('fixture')
(p / '图.png').write_bytes(b'proof')
raise SystemExit(1)
""", ok=False)
        self.assertTrue((self.scratch / "project/Compositions/1.cut").exists())
        self.assertTrue((self.scratch / "profile/Views/work.view").exists())
        self.script("assert (s / 'test.wav').is_file()\n(s / 'test.wav').write_bytes(b'new')")
        self.call("audit", "demo")
        self.script("assert (s / 'test.wav').read_bytes() == b'new'\n"
                    "(s / 'last.json').write_text('{}')\n(p / '复现.md').write_text('ok')", finish=True)
        self.assertFalse(self.task.exists())
        self.assertEqual((self.proof / "复现.md").read_text(), "ok")
        self.assertEqual((self.proof / "图.png").read_bytes(), b"proof")

    def test_reject_stale_or_manual_works(self):
        self.script("(s / 'work.cut').write_text('fixture')")
        file = self.scratch / "work.cut"
        file.write_text("author")
        self.call("audit", "demo", ok=False)
        self.script("(s / 'work.cut').write_text('overwrite')", finish=True, ok=False)
        self.assertEqual(file.read_text(), "author")
        file.rename(self.root / "work.cut")
        extra = self.scratch / "manual.png"
        extra.write_text("keep")
        self.script("print('check')", finish=True, ok=False)
        extra.rename(self.root / "manual.png")
        self.script("print('check')", finish=True)

    def test_refuse_external_links_and_source(self):
        target = self.root / "save.wav"
        target.write_text("keep")
        for code, name in [("os.link('save.wav', s / 'a.wav')", "a.wav"),
                           ("(s / 'b.wav').symlink_to(Path.cwd() / 'save.wav')", "b.wav"),
                           ("(s / 'own.zig').write_text('keep')", "own.zig")]:
            self.script("(s / 'valid.json').write_text('{}')\n" + code, finish=True, ok=False)
            self.assertEqual((self.scratch / name).read_text(), "keep")
            (self.scratch / name).unlink()
        self.assertEqual(target.read_text(), "keep")
        self.script("print('check')", finish=True)

    def test_batch_protects_every_task(self):
        self.call("start", "other")
        self.script("(s / 'test.wav').write_text('fixture')")
        stale = self.root / ".local/task-records/other/proof/result.cti"
        stale.write_text("preserved")
        finish = ("finish", "demo", "other", "--merged", "--", sys.executable, "-B", "-c",
                  SCRIPT + "(p / 'accepted.md').write_text('checked')")
        self.call(*finish, ok=False)
        self.assertTrue((self.scratch / "test.wav").exists())
        self.assertTrue((self.task.parent / "other/scratch").exists())
        stale.rename(self.root / "stale")
        self.call(*finish)
        self.assertFalse(self.task.exists())
        self.assertFalse((self.task.parent / "other").exists())
        self.assertEqual((self.proof / "accepted.md").read_text(), "checked")

    def test_proof_is_bounded_and_never_deleted(self):
        for name in ["profile/Cache/compiled.dylib", "project/environment.json", "install.cti", "mine.cut", "mine.view",
                     "candidate.app/Contents/Info.plist", "big.wav", "unknown"]:
            path = self.proof / name
            path.parent.mkdir(exist_ok=True, parents=True)
            with path.open("wb") as f:
                f.write(b"keep")
                if name == "big.wav":
                    f.truncate(256 * 1024**2 + 1)
            self.call("audit", "demo", ok=False)
            self.script("print('check')", finish=True, ok=False)
            self.assertTrue(path.is_file())
            self.assertTrue(self.task.exists())
            path.rename(self.root / path.name)
            while path.parent != self.proof:
                path = path.parent
                path.rmdir()
        self.script("(p / 'report.json').write_text('{}')", finish=True)


if __name__ == "__main__":
    unittest.main()
