"""Run the development-task CLI against disposable checkouts and a fake Zig.

    python3 -B tests/tooling/dev_task.py
"""
import json
from hashlib import sha256
import os
from pathlib import Path
import plistlib
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[2]
PYTHON = (sys.executable, "-B", "-c")
PASS = (*PYTHON, "print('verified-in-main')")

# Use a real subprocess so argument boundaries and cache reuse are observable.
ZIG = """#!/usr/bin/env python3
import os, sys
from pathlib import Path
if sys.argv[1:] == ['version']:
    sys.exit(0)
args = sys.argv[1:]
if args[0] == 'translate-c':
    assert args[1:4] == ['-target', 'aarch64-macos', '-lc']
    header = Path(args[4]).resolve()
    assert header.name == 'Timeline.h'
    out = Path(os.environ['ZIG_LOCAL_CACHE_DIR']) / 'o' / ('c' * 32) / 'Timeline.zig'
    assert not out.exists()  # the verifier must never reuse the candidate
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(b'generated: ' + header.read_bytes())
    sys.stdout.buffer.write(out.read_bytes())
    if Path(os.environ['CUTRANS_SCRATCH_DIR']) in out.parents and (header.parent / 'edit').exists():
        (header.parent / 'Canvas.h').write_text('edited during replay')
    sys.exit(0)
assert args[0] == 'build', args
prefixes = [args[i+1] for i, x in enumerate(args) if x in ('--prefix', '-p')]
assert len(prefixes) == 1, args
task = Path(os.environ['CUTRANS_TASK_DIR'])
assert task.parent == Path.cwd()/'.local/tasks'
assert Path(os.environ['CUTRANS_APP_DIR']) == task/'app'
assert Path(os.environ['CUTRANS_PROOF_DIR']) == Path.cwd()/'.local/task-records'/task.name/'proof'
for key in ['local', 'global']:
    cache = Path(os.environ['ZIG_' + key.upper() + '_CACHE_DIR'])
    assert cache == task/'cache'/key
    obj = cache/'o/hash/input.o'
    obj.parent.mkdir(parents=True, exist_ok=True)
    with obj.open('a') as f:
        f.write('x')
prefix = Path(prefixes[0]).resolve()
assert prefix in (task/'build', Path.cwd()/'custom prefix'), args
binary = prefix/'bin/test'
binary.parent.mkdir(parents=True, exist_ok=True)
binary.write_text(repr(args))
"""


def put(path, text="keep", executable=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    if executable:
        path.chmod(0o755)
    return path


class DevTask(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="cutrans-task-", dir=os.getenv("CUTRANS_SCRATCH_DIR"))
        self.addCleanup(temp.cleanup)
        parent = Path(temp.name).resolve()
        self.root = parent / "开发 工作区"
        self.tasks = self.root / ".local/tasks"
        self.records = self.root / ".local/task-records"
        tools = self.root / "tools"
        tools.mkdir(parents=True)
        (tools / "maintenance").mkdir()
        for name in ("dev_task.py", "dev_space.py", "setup.sh", "maintenance/__init__.py", "maintenance/version.py"):
            shutil.copy2(ROOT / "tools" / name, tools / name)
        self.version = put(self.root / "src/host/version.zig", 'pub const version = "0.49.0";\npub const build = 116;\n')
        self.cli = (sys.executable, "-B", tools / "dev_task.py")
        self.env = dict(HOME=str(parent), TMPDIR=str(parent), PYTHONDONTWRITEBYTECODE="1",
                        PATH=f"{parent}/bin:/usr/bin:/bin:/usr/sbin:/sbin")
        put(parent / "bin/zig", ZIG, True)
        self.protected = [put(self.root / path) for path in (
            ".zig-cache/o/main/object.o", "zig-out/bin/cutrans", "out/正式版.app/Contents/MacOS/cutrans",
            ".local/old/project.cut", "src/main.zig")]
        self.addCleanup(self.check_protected)

    def check_protected(self):
        for artifact in self.protected:
            self.assertEqual(artifact.read_text(), "keep", artifact)

    def call(self, *args, ok=True):
        proc = subprocess.run([*self.cli, *args], cwd=self.root.parent, env=self.env,
                              capture_output=True, text=True, timeout=15)
        output = proc.stdout + proc.stderr
        self.assertEqual(proc.returncode == 0, ok, (args, output))
        self.assertNotIn("Traceback", output)
        return output

    def wait_for(self, marker):
        deadline = time.monotonic() + 10
        while not (self.root / marker).exists():
            self.assertLess(time.monotonic(), deadline, marker)
            time.sleep(.05)

    def test_reuse_and_acceptance(self):
        self.call("start", "rig")
        task = self.tasks / "rig"
        proof = self.records / "rig/proof"
        self.assertIn("rig\tactive", self.call("list"))
        self.call("build", "rig", "-Doptimize=ReleaseSafe")
        self.call("run", "rig", "--", "zig", "build", "-Dtest=a b")
        self.assertIn("'-Dtest=a b'", (task / "build/bin/test").read_text())
        for key in ("global", "local"):
            self.assertEqual((task / f"cache/{key}/o/hash/input.o").read_text(), "xx")
        self.call("run", "rig", "--", *PYTHON,
                  "import os,sys,pathlib; pathlib.Path(os.environ['CUTRANS_PROOF_DIR'],"
                  "'proof.txt').write_text(repr(sys.argv[1:]))", "中文 *", "--merged", "x;y")
        app = task / "app/Cutrans 0.49.app/Contents"
        put(app / "MacOS/cutrans")
        put(app / "MacOS/cutrans-headless")
        put(app / "Resources/Runtime/libcutrans-llvm.dylib")
        # A successful agent build does not authorize disposal.
        self.call("finish", "rig", "--", *PYTHON, "open('too-early','w')", ok=False)
        self.assertFalse((self.root / "too-early").exists())
        self.call("finish", "rig", "--merged", "--", *PYTHON, "import sys; sys.exit(9)", ok=False)
        self.assertIn("rig\tfailed", self.call("list"))
        self.assertTrue((app / "MacOS/cutrans").is_file())
        self.assertTrue((task / "cache/local/o/hash/input.o").is_file())
        self.call("finish", "rig", "--merged", "--", *PYTHON,
                  "import os,pathlib; assert pathlib.Path('src/main.zig').is_file(); "
                  "assert not any(k in os.environ for k in ('CUTRANS_TASK_DIR', 'CUTRANS_APP_DIR', "
                  "'ZIG_LOCAL_CACHE_DIR', 'ZIG_GLOBAL_CACHE_DIR')); "
                  "pathlib.Path(os.environ['CUTRANS_PROOF_DIR'], 'accepted.txt').write_text('yes')")
        self.assertFalse(task.exists())
        self.assertEqual((proof / "proof.txt").read_text(), repr(["中文 *", "--merged", "x;y"]))
        self.assertEqual((proof / "accepted.txt").read_text(), "yes")
        attempts = [log.read_text() for log in proof.parent.glob("finish-*.log")]
        self.assertTrue(any("exit=9" in log for log in attempts))
        self.assertTrue(any("exit=0" in log for log in attempts))
        self.call("start", "rig", ok=False)

    def test_joint_acceptance(self):
        names = ("paint", "rig")

        def states():
            return [json.loads((self.records / n / "status.json").read_text())["state"]
                    for n in names]

        for name in names:
            self.call("start", name)
            self.call("build", name)
        finish = ("finish", *names, "--merged", "--")
        self.call("finish", "paint", "paint", "--merged", "--", *PASS, ok=False)
        self.call(*finish, *PYTHON, "import sys; sys.exit(4)", ok=False)
        self.assertEqual(states(), ["failed", "failed"])
        project = put(self.tasks / "rig/build/unmerged.cut")
        self.call(*finish, *PASS, ok=False)
        self.assertEqual(states(), ["retained", "retained"])
        for name in names:
            self.assertTrue((self.tasks / name / "build/bin/test").exists())
        project.rename(self.root / "unmerged.cut")
        self.call(*finish, *PYTHON, "open('count','a').write('x'); print('both-accepted')")
        self.assertEqual((self.root / "count").read_text(), "x")
        self.assertEqual(states(), ["recycled", "recycled"])
        for name in names:
            self.assertFalse((self.tasks / name).exists())
            record = self.records / name
            status = json.loads((record / "status.json").read_text())
            self.assertEqual(Path(status["proof"]), self.records / names[0] / "proof")
            log = (record / status["log"]).read_text()
            self.assertIn("both-accepted", log)
            self.assertIn("exit=0", log)

    def test_concurrent_owners(self):
        self.call("start", "a")
        self.call("start", "b")
        hold = """import time, pathlib
pathlib.Path('ready').touch()
while not pathlib.Path('release').exists():
    time.sleep(.05)
"""
        with subprocess.Popen([*self.cli, "run", "a", "--", *PYTHON, hold], cwd=self.root,
                              env=self.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as child:
            try:
                self.wait_for("ready")
                self.call("audit", "a", ok=False)
                self.call("finish", "a", "--merged", "--", *PASS, ok=False)
                self.call("build", "b")
                self.call("finish", "b", "--merged", "--", *PASS)
                self.assertTrue((self.tasks / "a").is_dir())
                self.assertFalse((self.tasks / "b").exists())
            finally:
                (self.root / "release").touch()
                output, _ = child.communicate(timeout=10)
        self.assertEqual(child.returncode, 0, output)
        self.call("finish", "a", "--merged", "--", *PASS)

    def test_inherited_lock(self):
        self.check_background_worker(final=False)

    def test_worker_spawned_during_acceptance(self):
        self.check_background_worker(final=True)

    def check_background_worker(self, final):
        # The worker is idle and inherits only the descriptors passed by
        # the CLI. Even after its driver exits, cleanup has to wait for it.
        worker = """import os, time, pathlib
pathlib.Path('running').touch()
deadline = time.monotonic() + 20
while not pathlib.Path('stop').exists() and time.monotonic() < deadline:
    time.sleep(.05)
os.closerange(3, 1024)
pathlib.Path('stopped').touch()
"""
        spawn = ("from subprocess import Popen, DEVNULL; import time, pathlib; "
                 f"Popen({[*PYTHON, worker]!r}, close_fds=False, "
                 "stdin=DEVNULL, stdout=DEVNULL, stderr=DEVNULL)\n"
                 "deadline = time.monotonic() + 10\n"
                 "while not pathlib.Path('running').exists():\n"
                 "    assert time.monotonic() < deadline\n"
                 "    time.sleep(.05)\n")
        self.call("start", "child")
        try:
            if final:
                self.call("finish", "child", "--merged", "--", *PYTHON, spawn, ok=False)
            else:
                self.call("run", "child", "--", *PYTHON, spawn)
                self.call("finish", "child", "--merged", "--", *PASS, ok=False)
            self.assertTrue((self.tasks / "child").is_dir())
        finally:
            (self.root / "stop").touch()
        self.wait_for("stopped")
        self.call("finish", "child", "--merged", "--", *PASS)

    def test_cached_plugin_in_a_temporary_user(self):
        self.call("start", "modules")
        scratch = self.tasks / "modules/scratch"
        run = ("run", "modules", "--", *PYTHON)
        script = ("from pathlib import Path; import os; "
                  "home=Path(os.environ['CUTRANS_SCRATCH_DIR'])/'u'; "
                  "(home/'Cache').mkdir(parents=True, exist_ok=True); ")
        module = scratch / "u/Cache" / ("a" * 64 + ".dylib")
        header = struct.pack("<8I", 0xfeedfacf, 0x0100000c, 0, 6, 0, 0, 0, 0)
        marker = "(home/'root.json').write_text('{\"format\":\"cutrans.root/1\"}'); "
        for prefix, file, data in (("", module, header), (marker, module, bytes(32)),
                                   (marker, module.with_name("unknown.dylib"), header)):
            self.call(*run, script + prefix + f"Path({str(file)!r}).write_bytes({data!r})", ok=False)
            self.assertTrue(file.is_file())
            file.unlink()
        self.call(*run, script + marker + f"Path({str(module)!r}).write_bytes({header!r})")
        self.call("audit", "modules")
        self.call("finish", "modules", "--merged", "--", *PASS)

    def test_environment_counter_requires_a_managed_environment(self):
        self.call("start", "session")
        scratch = self.tasks / "session/scratch"
        home = scratch / "临时用户"
        project = home / "Environments/练习"
        counter = project / "next"
        run = ("run", "session", "--", *PYTHON)
        create = """import json, os, pathlib
home = pathlib.Path(os.environ['CUTRANS_SCRATCH_DIR']) / '临时用户'
project = home / 'Environments/练习'
project.mkdir(parents=True)
(home / 'root.json').write_text('{"format":"cutrans.root/1"}')
table = dict(format='cutrans.environment/1', id='00112233-4455-6677-8899-aabbccddeeff',
             revision=1, compositions={'2': 'a'*64}, assets={'5': {}}, folders={}, plugins={})
(project / 'environment.json').write_text(json.dumps(table))
counter = project / 'next'
"""
        self.call(*run, create + "counter.write_bytes(b'8\\n')")
        self.call("audit", "session")
        # A plausible advance by hand is still an unregistered change.
        counter.write_bytes(b"9\n")
        self.call("audit", "session", ok=False)
        self.assertEqual(counter.read_bytes(), b"9\n")
        counter.unlink()
        cmd = f"from pathlib import Path; counter = Path({str(counter)!r}); "
        for data in (b"1\n", b"5\n", b"0\n", b"06\n", b"6", b"6\n7\n", b"9007199254740992\n"):
            self.call(*run, cmd + f"counter.write_bytes({data!r})", ok=False)
            self.assertEqual(counter.read_bytes(), data)
            counter.unlink()
        for f in (scratch / "next", project / "sub/next", home / "Environments/孤立/next"):
            self.call(*run, cmd + f"p = Path({str(f)!r}); p.parent.mkdir(exist_ok=True); "
                      "p.write_bytes(b'6\\n')", ok=False)
            self.assertTrue(f.exists())
            f.unlink()
        for marker in (home / "root.json", project / "environment.json"):
            original = marker.read_bytes()
            self.call(*run, cmd + f"Path({str(marker)!r}).write_text('{{}}'); "
                      "counter.write_bytes(b'6\\n')", ok=False)
            self.assertTrue(counter.exists())
            counter.unlink()
            self.call(*run, cmd + f"Path({str(marker)!r}).write_bytes({original!r})")
        target = put(self.root / "outside", "6\n")
        for code in (f"counter.symlink_to({str(target)!r})", f"import os; os.link({str(target)!r}, counter)"):
            self.call(*run, cmd + code, ok=False)
            counter.unlink()
            self.assertEqual(target.read_text(), "6\n")
        catalog = project / "environment.json"
        table = json.loads(catalog.read_bytes())
        for origins in ({}, {"2": {"/track#a": "bad"}}, {"6": {"/track#a": "a"*64}},
                        {"2": {"/track#a": "a"*64}}):
            table["memberOrigins"] = origins
            valid = "2" in origins and len(origins["2"]["/track#a"]) == 64
            self.call(*run, cmd + f"Path({str(catalog)!r}).write_bytes({json.dumps(table).encode()!r}); "
                      "counter.write_bytes(b'6\\n')", ok=valid)
            if not valid:
                counter.unlink()
        self.call("finish", "session", "--merged", "--", *PASS)
        self.assertFalse(scratch.exists())

    def test_unknown_content_and_escape(self):
        for name in ("../old", ".", "..", str(self.root / ".local/old"), "a/b"):
            self.call("start", name, ok=False)
        self.call("start", "owner")
        self.call("build", "owner")
        root = self.tasks / "owner"
        for name in ("notes.md", "build/work.cut", "app/session.wav", "cache/local/o/hash/sketch.zig"):
            extra = put(root / name)
            self.call("finish", "owner", "--merged", "--", *PASS, ok=False)
            self.assertIn("owner\tretained", self.call("list"))
            self.assertEqual(extra.read_text(), "keep")
            self.assertTrue((root / "build/bin/test").exists())
            extra.rename(self.root / extra.name)
        external = self.root / ".local/old"
        (self.tasks / "alias").symlink_to(external)
        self.call("finish", "alias", "--merged", "--", *PASS, ok=False)
        link = root / "build/bin/escape"
        link.symlink_to(external)
        self.call("finish", "owner", "--merged", "--", *PASS, ok=False)
        self.assertTrue(link.is_symlink())
        link.unlink()
        self.call("finish", "owner", "--merged", "--", *PASS)

    def test_cross_link_libraries_are_narrowly_identified(self):
        self.call("start", "linux")
        obj = put(self.tasks / "linux/cache/local/o" / ("b" * 32) / "mesh.obj", "v 1 2 3\n" * 10)
        self.call("audit", "linux", ok=False)
        coff = struct.pack("<HHIIIHH", 0x8664, 1, 0, 60, 1, 0, 0) + b".text" + bytes(35 + 18)
        obj.write_bytes(coff + bytes(4))
        self.call("audit", "linux", ok=False)
        obj.write_bytes(coff + bytes([4, 0, 0, 0]))
        self.call("audit", "linux")
        cache = self.tasks / "linux/cache/global/o" / ("a" * 32)
        stub = put(cache / "libc.so.6", "unrelated")
        self.call("audit", "linux", ok=False)
        stub.write_bytes(b"\x7fELF\x02\x01\x01" + bytes(9) + b"\x03\0\xb7\0")
        self.call("audit", "linux", ok=False)
        put(cache / "c.s")
        script = put(cache / "all.map", "unrelated")
        self.call("audit", "linux", ok=False)
        script.write_text("GLIBC_2.0 { };\nGLIBC_2.19 { };\n")
        self.call("audit", "linux")
        for name in ("kernel32.lib", "ntdll.lib", "my-own.lib"):
            archive = put(cache / name, "!<arch>\nuser data")
            self.call("audit", "linux", ok=False)
            self.assertEqual(archive.read_text(), "!<arch>\nuser data")
            archive.unlink()
        other = put(cache / "libaudio.so.1")
        self.call("audit", "linux", ok=False)
        self.assertEqual(other.read_text(), "keep")
        other.rename(self.root / other.name)
        self.call("finish", "linux", "--merged", "--", *PASS)

    def test_busy_artifact(self):
        self.call("start", "busy")
        self.call("build", "busy")
        artifact = self.tasks / "busy/build/bin/test"
        with artifact.open():
            self.call("finish", "busy", "--merged", "--", *PASS, ok=False)
            self.assertTrue(artifact.is_file())
        self.call("finish", "busy", "--merged", "--", *PASS)

    def test_reattach_changed_device_only(self):
        self.call("start", "volume")
        task = self.tasks / "volume"
        record = self.records / "volume"
        path = record / "identity.json"
        actual = json.loads(path.read_text())
        self.call("reattach", "volume", ok=False)
        moved = json.loads(path.read_text())
        for row in moved["directories"]:
            row[0] += 1
        for part in ("token", "inode", "mixed"):
            change = json.loads(json.dumps(moved))
            if part == "token":
                change["token"] = "unrelated"
            elif part == "inode":
                change["directories"][1][1] += 1
            else:
                change["directories"][2][0] += 1
            path.write_text(json.dumps(change))
            self.call("reattach", "volume", ok=False)
            self.assertEqual(json.loads(path.read_text()), change)
        path.write_text(json.dumps(moved))
        self.call("audit", "volume", ok=False)
        unknown = put(task / "scratch" / "unknown.cut")
        self.call("reattach", "volume", ok=False)
        self.assertEqual(json.loads(path.read_text()), moved)
        unknown.rename(self.root / "unknown.cut")
        status = (record / "status.json").read_bytes()
        self.call("reattach", "volume")
        self.assertEqual(json.loads(path.read_text()), actual)
        self.assertEqual(json.loads(next(record.glob("before-remount-*.json")).read_text()), moved)
        self.assertEqual((record / "status.json").read_bytes(), status)
        self.call("audit", "volume")
        self.call("finish", "volume", "--merged", "--", *PASS)

    def test_directory_ownership(self):
        # An unregistered directory with a plausible layout still belongs to the user.
        self.protected.append(put(self.tasks / "manual/build/bin/test"))
        self.call("start", "manual", ok=False)
        self.call("finish", "manual", "--merged", "--", *PASS, ok=False)
        self.call("start", "swap")
        task = self.tasks / "swap"
        task.rename(self.tasks / "original")
        self.protected.append(put(task / "build/bin/test"))
        self.call("finish", "swap", "--merged", "--", *PASS, ok=False)

    def test_symlinked_task_parent(self):
        self.tasks.symlink_to(self.root / ".local/old")
        self.call("start", "escape", ok=False)
        self.assertFalse((self.root / ".local/old/escape").exists())

    def test_marker_links(self):
        self.call("start", "linked")
        marker = self.tasks / "linked/.cutrans-task"
        saved = self.root / "identity"
        marker.rename(saved)
        marker.symlink_to(saved)
        self.call("finish", "linked", "--merged", "--", *PASS, ok=False)
        marker.unlink()
        os.link(saved, marker)
        self.call("finish", "linked", "--merged", "--", *PASS, ok=False)
        self.assertTrue(marker.samefile(saved))

    def test_packages_are_not_host_outputs(self):
        self.call("start", "sdk")
        self.call("build", "sdk")
        task = self.tasks / "sdk"
        self.call("audit", "sdk", "extra", "name", ok=False)
        for name in ("build/author-tests/demo.cti", "build/Plugins-review/demo.cti",
                     "build/store-review/current.json", "build/build-review/bin/cutrans",
                     "cache/local/o/hash/demo.cti", "app/Cutrans 0.49.app/Contents/Resources/demo.cti",
                     "app/Cutrans 0.49.app/Contents/Resources/Runtime/other.dylib"):
            with self.subTest(path=name):
                extra = put(task / name)
                self.call("audit", "sdk", ok=False)
                self.call("finish", "sdk", "--merged", "--", *PASS, ok=False)
                self.assertEqual(extra.read_text(), "keep")
                extra.rename(self.root / extra.name)
        self.call("audit", "sdk")
        self.call("finish", "sdk", "--merged", "--", *PASS)

    def test_bundle_rejects_links(self):
        self.call("start", "host")
        app = self.tasks / "host/app/Cutrans 0.49.app/Contents"
        program = put(app / "MacOS/cutrans")
        link = app / "MacOS/cutrans-headless"
        for kind in ("symlink", "hardlink"):
            if kind == "symlink":
                link.symlink_to(program.name)
            else:
                os.link(program, link)
            self.call("finish", "host", "--merged", "--", *PASS, ok=False)
            self.assertEqual(link.read_text(), "keep")
            link.unlink()
        self.call("finish", "host", "--merged", "--", *PASS)

    def test_only_the_app_from_the_current_version_source_can_be_recycled(self):
        self.call("start", "identity")
        app = self.tasks / "identity/app/Cutrans 1.20.app"
        binary = put(app / "Contents/MacOS/cutrans")
        self.call("audit", "identity", ok=False)
        new = 'pub const build = 991;\npub const version = "1.20.3";\n'
        self.version.write_text(new)
        self.call("audit", "identity")
        self.version.write_text(new + 'pub const version = "0.49.0";\n')
        self.call("audit", "identity", ok=False)
        self.assertEqual(binary.read_text(), "keep")
        self.version.write_text(new)
        app.rename(app.with_name("Cutrans 0.49.app"))
        self.call("finish", "identity", "--merged", "--", *PASS, ok=False)

    def test_runtime_probe_requires_exact_path_bytes_and_source(self):
        self.call("start", "llvm")
        cache = self.tasks / "llvm/cache/local/tmp"
        probe = "void *ct_service(void *c, const void *v) { return c; }"
        file = put(cache / ("a" * 32 + "-stdin.c"), probe)
        source = self.root / "tools/build/build_runtime.py"
        source.parent.mkdir()
        shutil.copy2(ROOT / "tools/build/build_runtime.py", source)
        self.call("audit", "llvm", ok=False)
        report = self.records / "llvm/proof/compiler.json"
        for digest in ("0" * 64, sha256(source.read_bytes()).hexdigest()):
            report.write_text(json.dumps({"inputs": {"tools/build/build_runtime.py": digest}}))
            self.call("audit", "llvm", ok=digest != "0" * 64)
        for other in (cache / "author.c", cache.parent / "o" / file.name):
            path = put(other, probe)
            self.call("audit", "llvm", ok=False)
            path.rename(self.root / path.name)
        file.write_text(probe + " ")
        self.call("finish", "llvm", "--merged", "--", *PASS, ok=False)
        self.assertEqual(file.read_text(), probe + " ")
        file.write_text(probe)
        self.call("finish", "llvm", "--merged", "--", *PASS)

    def test_translation_must_reproduce_before_it_can_be_recycled(self):
        api = self.root / "sdk/api"
        header = put(api / "Timeline.h", "timeline")
        for include in ("Canvas.h", "Cutrans.h", "media/Location.h"):
            put(api / include)
        self.call("start", "header")
        task = self.tasks / "header"
        translated = task / "cache/local/o" / ("c" * 32) / "Timeline.zig"
        self.call("run", "header", "--", "zig", "translate-c", "-target", "aarch64-macos", "-lc", str(header))
        self.assertEqual(translated.read_text(), "generated: timeline")
        # The final gate and read-only audits must work without a compiler.
        (self.root.parent / "bin/zig").unlink()
        self.call("audit", "header")
        for source in (header, api / "Canvas.h", api / "media/Location.h"):
            original = source.read_text()
            source.write_text("changed header")
            self.call("audit", "header", ok=False)
            source.write_text(original)
        for name in ("cache/local/o/" + "a" * 32 + "/Timeline.zig",
                     "cache/global/o/" + "c" * 32 + "/Timeline.zig",
                     "cache/local/o/" + "c" * 32 + "/Sketch.zig"):
            extra = put(task / name, translated.read_text())
            self.call("audit", "header", ok=False)
            extra.unlink()
        self.call("finish", "header", "--merged", "--", *PASS)
        self.assertFalse(task.exists())

    def test_replay_never_adopts_an_edited_or_unrelated_translation(self):
        api = self.root / "sdk/api"
        for name in ("Timeline.h", "Canvas.h", "Cutrans.h", "media/Location.h"):
            put(api / name)
        for case in ("preexisting", "unrelated", "edited", "racing"):
            self.call("start", case)
            path = self.tasks / case / "cache/local/o" / ("c" * 32) / "Timeline.zig"
            run = ("run", case, "--")
            if case == "preexisting":
                put(path, "generated: keep")
            elif case == "unrelated":
                self.call(*run, *PYTHON, f"from pathlib import Path; p = Path({str(path)!r}); "
                          "p.parent.mkdir(parents=True); p.write_text('personal source')")
            else:
                if case == "racing":
                    put(api / "edit")
                self.call(*run, "zig", "translate-c", "-target", "aarch64-macos", "-lc", str(api / "Timeline.h"))
                if case == "edited":
                    self.call("audit", case)
                    path.write_text("edited generated: keep")
                else:
                    self.assertEqual((api / "Canvas.h").read_text(), "edited during replay")
            expected = path.read_bytes()
            self.call(*run, *PYTHON, "print('other command')")
            self.call("finish", case, "--merged", "--", *PASS, ok=False)
            self.assertEqual(path.read_bytes(), expected)

    def test_failed_step_after_translation_does_not_prevent_retry(self):
        for name in ("Timeline.h", "Canvas.h", "Cutrans.h", "media/Location.h"):
            put(self.root / "sdk/api" / name)
        self.call("start", "retry")
        self.call("run", "retry", "--", *PYTHON,
                  "import subprocess; subprocess.run(['zig', 'translate-c', '-target', "
                  "'aarch64-macos', '-lc', 'sdk/api/Timeline.h'], check=True); raise SystemExit(9)", ok=False)
        self.assertIn("retry\tfailed", self.call("list"))
        self.call("audit", "retry")
        self.call("finish", "retry", "--merged", "--", *PASS)

    def test_build_entry_points(self):
        self.call("start", "gui")
        task = self.tasks / "gui"
        build = task / "build"
        custom = self.root / "custom prefix/bin/test"
        run = ("run", "gui", "--")
        self.call(*run, "./tools/setup.sh", "test")
        self.assertEqual((build / "bin/test").read_text(), repr(["build", "--prefix", str(build), "test"]))
        self.call(*run, "./tools/setup.sh", "--prefix", "custom prefix")
        self.assertEqual(custom.read_text(), repr(["build", "--prefix", "custom prefix"]))
        self.call(*run, "zig", "build", "--prefix", "custom prefix", "test")
        self.assertEqual(custom.read_text(), repr(["build", "--prefix", "custom prefix", "test"]))
        for command in (("build", "gui"), (*run, "./tools/setup.sh")):
            self.assertIn("自定义构建输出请放在托管任务目录以外",
                          self.call(*command, "--prefix", str(task / "private"), ok=False))
        self.assertFalse((task / "private").exists())

        # Run the current bundle builder with stand-ins for the Mach-O
        # inspection and signing tools. Preserve the real copy and plist logic.
        for name in ("release/__init__.py", "release/build_release.py", "release/build_image.py", "freeze.py",
                     "build/__init__.py", "build/build_runtime.py"):
            (self.root / "tools" / name).parent.mkdir(exist_ok=True)
            shutil.copy2(ROOT / "tools" / name, self.root / "tools" / name)
        put(self.root / "tests/system/frozen.py", "exercise = offline = None")
        image = (sys.executable, "-B", "tools/release/build_image.py")
        self.assertIn("组装本机发行镜像", self.call(*run, *image, "--help"))
        self.call(*run, *image, "--typo", ok=False)
        self.assertFalse((self.root / "out/releases").exists())
        template = Path("src/platform/macos/Info.plist")
        source = put(self.root / template, (ROOT / template).read_text())
        info = plistlib.loads(source.read_bytes())
        icon = put(self.root / "src/platform/macos/Cutrans.icns", "test icon")
        license_name = "vendor/nanoui/third_party/licenses/example.txt"
        put(self.root / license_name, "license text")
        for name in ("cutrans", "cutrans-headless"):
            put(build / "bin" / name, name, executable=True)
        self.call(*run, *PYTHON, """
import os, sys
from pathlib import Path
sys.path.insert(0, "tools")
from release import build_release as release
assert release.release == Path.cwd() / 'out/releases/Cutrans 0.49 · 构建 116'
for base in ('out/releases/Cutrans 0.49 · 构建 99', 'out/Cutrans 0.49 · 构建 999'):
    (Path(base) / release.embedded).mkdir(parents=True)
latest = release.release / release.embedded
latest.mkdir(parents=True)
assert release.runtime_default() == latest
archive = Path(os.environ['CUTRANS_SCRATCH_DIR']) / 'compiler.zip'
archive.write_bytes(b'fixture')
assert release.runtime_default() == archive
stage = Path(os.environ['CUTRANS_APP_DIR'])
runtime = stage / release.embedded
runtime.mkdir(parents=True)
(runtime / release.compiler).write_bytes(b'compiler')
release.inspect = lambda path: dict(minOS='14.2' if path.name == release.compiler else '13.0')
release.sign = [sys.executable, '-B', '-c', 'import sys; print(sys.argv[1])']
release.bundle(stage, Path(os.environ['CUTRANS_TASK_DIR']) / 'build/bin',
               dict(inputs=['vendor/nanoui/third_party/licenses/example.txt']))
""")
        contents = task / "app/Cutrans 0.49.app/Contents"
        for name in ("cutrans", "cutrans-headless"):
            self.assertEqual((contents / "MacOS" / name).read_bytes(), (build / "bin" / name).read_bytes())
        self.assertEqual((contents / "Resources/Cutrans.icns").read_bytes(), icon.read_bytes())
        self.assertEqual((contents / "Resources/NanoUI/third_party/licenses/example.txt").read_text(), "license text")
        self.assertEqual((task / "app/Runtime/libcutrans-llvm.dylib").read_bytes(), b"compiler")
        self.assertEqual(plistlib.loads((contents / "Info.plist").read_bytes()),
                         dict(info, LSMinimumSystemVersion="14.2", CFBundleVersion="116",
                              CFBundleDisplayName="Cutrans 0.49", CFBundleName="Cutrans 0.49",
                              CFBundleIdentifier="app.cutrans.studio49.b116",
                              CFBundleShortVersionString="0.49.0"))
        self.assertEqual(plistlib.loads(source.read_bytes()), info)
        log = self.records / "gui" / json.loads((self.records / "gui/status.json").read_text())["log"]
        self.assertEqual(log.read_text().splitlines()[1:3], [
            "Cutrans 0.49.app/Contents/MacOS/cutrans-headless", "Cutrans 0.49.app",
        ])
        self.call("finish", "gui", "--merged", "--", *PASS)
        self.assertFalse(task.exists())
        self.assertEqual(custom.read_text(), repr(["build", "--prefix", "custom prefix", "test"]))

    def test_low_space_stops_build_but_allows_acceptance(self):
        # A fixture threshold above the disk size avoids filling the volume.
        policy = self.root / "tools/dev_space.py"
        policy.write_text(policy.read_text().replace("30 * GIB", "2**80"))
        self.call("start", "budget")
        self.assertIn("暂停新构建", self.call("build", "budget", ok=False))
        self.assertFalse((self.tasks / "budget/build/bin/test").exists())
        finish = ("finish", "budget", "--merged", "--")
        self.assertIn("暂停新构建", self.call(*finish, "./tools/setup.sh", ok=False))
        self.assertIn("暂停新构建", self.call(*finish, "zig", "build", ok=False))
        self.call(*finish, *PASS)
        self.assertFalse((self.tasks / "budget").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
