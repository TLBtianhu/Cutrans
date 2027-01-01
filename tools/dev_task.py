#!/usr/bin/env python3
"""Isolated, incremental builds with a separate, explicit integration gate."""
import argparse
from contextlib import ExitStack
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import time
import uuid

import dev_space
from maintenance.version import host_version

ROOT = Path(__file__).resolve().parents[1]
LOCAL = ROOT / ".local"
TASKS = LOCAL / "tasks"
RECORDS = LOCAL / "task-records"
DIRS = ("cache", "cache/local", "cache/global", "build", "app", "scratch")
MARKER = ".cutrans-task"
SCRATCH_INDEX = ".cutrans-scratch"
PROOF_LIMIT = 256 * 1024**2
PROOF_TYPES = frozenset("""
.md .txt .log .json .jsonl .tsv .csv .xml .html .htm .pdf .sha256 .diff .patch
.png .jpg .jpeg .webp .gif .svg .tif .tiff .wav .flac .aiff .ogg .mp3 .m4a .mp4 .mov .webm
""".split())
SESSION_TYPES = PROOF_TYPES | frozenset("""
.cut .view .cti .ctdata .gz .zip
.sqlite3 .sqlite3-wal .sqlite3-shm .db .db-shm .db-wal .lock .tmp .calls .out
""".split())
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}")


def directory(path):
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or path.resolve() != path
            or info.st_uid != os.getuid() or info.st_dev != ROOT.stat().st_dev):
        raise ValueError(f"拒绝接管目录或链接 {path}")
    return [info.st_dev, info.st_ino]


def identity(task, record):
    # Check both sides. A copied tree or a new directory at a stale path is
    # not the task created here, even when the name matches.
    paths = [task, *(task / item for item in DIRS), record, record / "proof"]
    ids = [directory(p) for p in paths]
    marker = task / MARKER
    if not stat.S_ISREG(marker.lstat().st_mode) or marker.stat().st_nlink != 1:
        raise ValueError("任务标识已被替换")
    return dict(name=task.name, token=marker.read_text(), directories=ids)


def check(task, record, registered):
    for p in (LOCAL, TASKS, RECORDS):
        directory(p)
    meta = record / "identity.json"
    if (meta.is_symlink() or not meta.is_file() or meta.stat().st_nlink != 1
            or json.loads(meta.read_text()) != registered
            or identity(task, record) != registered):
        raise ValueError("工作区与登记的任务不一致，保留全部内容")


def reattach(task, record, current):
    """Refresh a mount number only. The caller holds the record and build locks."""
    path = record / "identity.json"
    regular(path)
    original = path.read_bytes()
    old = json.loads(original)
    device = old["directories"][0][0]
    if type(device) is not int or device == current["directories"][0][0]:
        raise ValueError("设备号没有发生变更，保留原登记")
    expected = dict(current, directories=[[device, ino] for _, ino in current["directories"]])
    if old != expected:
        raise ValueError("任务标识或目录编号不一致，不能重新挂接")
    # Check the full tree, including the scratch ledger, before writing
    # anything. Never reset a failed job or mark a command as completed.
    preflight(task)
    regular(path)
    if path.read_bytes() != original or identity(task, record) != current:
        raise ValueError("预检过程中登记发生变化，保留全部内容")
    stamp = time.time_ns()
    with (record / f"before-remount-{stamp}.json").open("xb") as saved:
        saved.write(original)
    temp = record / f".remount-{stamp}"
    with temp.open("x") as out:
        json.dump(current, out)
    temp.replace(path)
    check(task, record, current)
    print(f"核对标识、全部目录编号和现场后更新设备号 {task.name} {device} → {current['directories'][0][0]}")


def status(record, state, proof, log=None, **extra):
    directory(record)
    temp = record / f".status-{uuid.uuid4().hex}"
    data = dict(state=state, proof=str(proof), log=log, time_ns=time.time_ns(), **extra)
    with temp.open("x") as output:
        json.dump(data, output, ensure_ascii=False)
    temp.replace(record / "status.json")


def start(task, record):
    if os.path.lexists(task) or os.path.lexists(record):
        raise ValueError("任务或历史记录已存在，请换用唯一任务名")
    record.mkdir(mode=0o700)
    (record / "proof").mkdir()
    task.mkdir(mode=0o700)
    for item in DIRS:
        (task / item).mkdir()
    (task / MARKER).write_text(uuid.uuid4().hex)
    (task / SCRATCH_INDEX).write_bytes((task / MARKER).read_bytes())
    (record / "identity.json").write_text(json.dumps(identity(task, record)))
    status(record, "active", record / "proof")
    print(f"任务目录 {task}\n临时测试现场 {task / 'scratch'}\n验收资料 {record / 'proof'}")


def isolated_command(task, command, env):
    env.update(CUTRANS_TASK_DIR=str(task), CUTRANS_APP_DIR=str(task / "app"),
               ZIG_LOCAL_CACHE_DIR=str(task / "cache/local"),
               ZIG_GLOBAL_CACHE_DIR=str(task / "cache/global"))
    zig = Path(command[0]).name == "zig" and command[1:2] == ["build"]
    setup = (ROOT / command[0]).resolve() == ROOT / "tools/setup.sh"
    if not (zig or setup):
        return command
    options = command[:command.index("--") if "--" in command else None]
    explicit = False
    for i, flag in enumerate(options):
        if flag in {"-p", "--prefix"} and i + 1 < len(options):
            prefix = options[i + 1]
        elif flag.startswith("--prefix="):
            prefix = flag.partition("=")[2]
        else:
            continue
        explicit = True
        output = (ROOT / prefix).resolve()
        if output.is_relative_to(TASKS) and output != task / "build":
            raise ValueError("自定义构建输出请放在托管任务目录以外")
    if zig and not explicit:
        return [*command[:2], "--prefix", str(task / "build"), *command[2:]]
    return command


def run_command(tasks, command, final, locks, log, proof):
    env = os.environ.copy()
    env["CUTRANS_PROOF_DIR"] = str(proof)
    env["CUTRANS_SCRATCH_DIR"] = str(tasks[0] / "scratch")
    check_scratch(tasks[0])
    if final:
        env.pop("CUTRANS_BUILD_GUARD", None)
    else:
        env["CUTRANS_BUILD_GUARD"] = str(ROOT)
        command = isolated_command(tasks[0], command, env)
        buckets = translation_buckets(tasks[0])
    # A persistent log, including failed attempts. Do not record arbitrary
    # command arguments or environment values, which may contain credentials.
    with ExitStack() as files:
        outputs = [files.enter_context((RECORDS / p.name / log).open("xb")) for p in tasks]
        for out in outputs:
            out.write(f"{log} {Path(command[0]).name}\n".encode())
            out.flush()
        # A verifier may leave a background child even after closing its
        # standard streams. Keep it visible to the open-file probe until exit.
        witnesses = [files.enter_context((p / MARKER).open("rb")).fileno() for p in tasks]
        try:
            with subprocess.Popen(command, cwd=ROOT, env=env, pass_fds=(*locks, *witnesses),
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as child:
                for buf in iter(lambda: child.stdout.read1(65536), b""):
                    for out in outputs:
                        out.write(buf)
                        out.flush()
                    sys.stdout.buffer.write(buf)
                    sys.stdout.buffer.flush()
                code = child.wait()
        finally:
            # An interrupted verifier may have produced valid scratch files.
            # Keep them registered for retry, never reclaim them on failure.
            check_scratch(tasks[0], record=True)
        for out in outputs:
            out.write(f"\nexit={code}\n".encode())
            out.flush()
            os.fsync(out.fileno())
            print(f"记录 {out.name}")
    if not final:
        check_proof(proof)
        # A later step can fail after Zig has already populated its cache.
        # A retry will reuse that output and cannot attest to its origin.
        try:
            remember_translation(tasks[0], buckets, env, locks)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            if not code:
                raise
            print(f"未完成 Timeline.zig 复译，保留缓存。{exc}", file=sys.stderr)
    return code


def generated(rel):
    """Admit only compiler output and the known Cutrans distribution layout."""
    parts = rel.parts
    name, ext = rel.name, rel.suffix
    if parts[0] == "cache":
        # A developer's source file should survive even if it was saved
        # inside a hash directory. Zig generates these names in this tree.
        if ext == ".zig" and name not in {
            "builtin.zig", "dependencies.zig", "options.zig",
        }:
            return False
        return (len(parts) >= 4 and parts[2] in {"b", "c", "h", "o", "p", "tmp", "z"}
                and ext in {"", ".o", ".a", ".d", ".bc", ".ll", ".zig", ".dylib",
                            ".h", ".gz", ".s", ".wasm"})
    if parts[0] == "build":
        return (len(parts) == 3 and ((parts[1] == "bin" and not ext)
                or (parts[1] == "lib" and ext in {".a", ".dylib"})))
    if parts[0] != "app":
        return False
    # build_release.bundle copies the runtime both into the signed bundle
    # and next to it for independent tools. Neither location ships plugins.
    runtime = {
        "libcutrans-llvm.dylib", "libcutrans-llvm.dylib.sha256",
        "LLVM-LICENSE.txt", "LLD-LICENSE.txt", "Zstd-LICENSE.txt", "NOTICE.txt",
    }
    if parts[1:-1] == ("Runtime",):
        return name in runtime
    if parts[1:3] != (host_version(ROOT).app, "Contents"):
        return False
    inside = parts[3:]
    if inside[:-1] == ("Resources", "Runtime"):
        return name in runtime
    if inside[:2] == ("Resources", "NanoUI"):
        return (inside[2:] in {("LICENSE",), ("THIRD_PARTY_NOTICES.md",)}
                or (inside[2:-1] == ("third_party", "licenses") and ext == ".txt"
                    and (ROOT / "vendor/nanoui/third_party/licenses" / name).is_file()))
    return inside in {
        ("Info.plist",), ("_CodeSignature", "CodeResources"), ("Resources", "Cutrans.icns"),
        ("MacOS", "cutrans"), ("MacOS", "cutrans-headless"),
    }


def walk(root, skip=None):
    # Path.rglob can silently skip an unreadable subtree. Refuse the whole
    # task instead, including when the unexamined entry is a directory.
    pending = [root]
    while pending:
        for path in pending.pop().iterdir():
            if path == skip:
                continue
            info = path.lstat()
            yield path, info
            if stat.S_ISDIR(info.st_mode):
                pending.append(path)


def regular(path):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid()
            or info.st_dev != ROOT.stat().st_dev or path.resolve() != path):
        raise ValueError(f"拒绝未托管的文件或链接 {path}")
    return info


def file_digest(path):
    result = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


def translation_buckets(task):
    # Only consider a newly created local output group. An existing file
    # must never acquire a receipt just because another command was run.
    objects = task / "cache/local/o"
    if not os.path.lexists(objects):
        return set()
    directory(objects)
    with os.scandir(objects) as items:
        return {item.name for item in items if dev_space.HASH.fullmatch(item.name)}


def translation_identity(path):
    headers = {}
    for name in ("Timeline.h", "Canvas.h", "Cutrans.h", "media/Location.h"):
        header = ROOT / "sdk/api" / name
        regular(header)
        headers[name] = file_digest(header)
    st = regular(path)
    return dict(bucket=path.parent.name, inode=st.st_ino, changed=st.st_ctime_ns,
                bytes=st.st_size, sha256=file_digest(path), headers=headers)


def remember_translation(task, before, env, locks):
    """Replay only the SDK translation in an empty local Zig cache during run."""
    objects = task / "cache/local/o"
    paths = (objects / key / "Timeline.zig" for key in translation_buckets(task) - before)
    candidates = {path: translation_identity(path) for path in paths if path.is_file()}
    if not candidates:
        return
    dev_space.check(ROOT)
    # The output contains paths into the local Zig installation. A single
    # hardcoded digest would not reproduce it on a different workstation.
    with tempfile.TemporaryDirectory(dir=task / "scratch") as scratch:
        cache = Path(scratch) / "local"
        output = Path(scratch) / "translated"
        with output.open("xb") as stream:
            subprocess.run(["zig", "translate-c", "-target", "aarch64-macos", "-lc",
                            ROOT / "sdk/api/Timeline.h"], cwd=scratch, stdout=stream,
                           env=dict(env, ZIG_LOCAL_CACHE_DIR=str(cache)), pass_fds=locks,
                           check=True, timeout=120)
        digest = file_digest(output)
        for path, identity in candidates.items():
            replay = cache / "o" / path.parent.name / path.name
            if not replay.is_file() or not identity["bytes"] or identity["sha256"] != digest:
                continue
            regular(replay)
            if file_digest(replay) != digest or translation_identity(path) != identity:
                continue
            receipt = RECORDS / task.name / f"translation-{path.parent.name}.json"
            with receipt.open("x") as note:
                json.dump(identity, note)


def verified_translation(task, rel, path):
    if (len(rel.parts) != 5 or rel.parts[:3] != ("cache", "local", "o")
            or rel.name != "Timeline.zig" or not dev_space.HASH.fullmatch(rel.parts[3])):
        return False
    receipt = RECORDS / task.name / f"translation-{path.parent.name}.json"
    if not receipt.is_file() or regular(receipt).st_size > 4096:
        return False
    return json.loads(receipt.read_bytes()) == translation_identity(path)


def check_proof(proof):
    """Permanent records are small, selected evidence. Never remove excess."""
    device = directory(proof)[0]
    size = 0
    for path, info in walk(proof):
        if (info.st_uid != os.getuid() or info.st_dev != device or
                path.suffix.lower() in {".app", ".cutpack"} or
                path.name.lower() in {"cache", ".zig-cache", "framecache.json", "library.json", "environment.json"}):
            raise ValueError(f"验收目录含测试现场，请改用 CUTRANS_SCRATCH_DIR，保留 {path}")
        if stat.S_ISDIR(info.st_mode):
            continue
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or
                path.suffix.lower() not in PROOF_TYPES):
            raise ValueError(f"验收目录只保存报告、复现说明和关键视听资料，保留 {path}")
        size += max(info.st_size, info.st_blocks * 512)
        if size > PROOF_LIMIT:
            raise ValueError(f"验收资料超过 {PROOF_LIMIT >> 20} MiB，请另存大文件后重试，保留 {proof}")


def environment_counter(rel, path, info):
    """Only Cutrans' issued-number file in a temporary user environment."""
    if (len(rel.parts) < 3 or rel.parts[-3] != "Environments" or path.name != "next"
            or not 2 <= info.st_size <= 17):
        return False
    raw = path.read_bytes()
    maximum = 9_007_199_254_740_991
    if not re.fullmatch(rb"[1-9][0-9]{0,15}\n", raw) or int(raw) > maximum:
        return False
    root = path.parents[2] / "root.json"
    catalog = path.parent / "environment.json"
    try:
        if regular(root).st_size > 4096:
            return False
        regular(catalog)
        marker = json.loads(root.read_bytes())
        table = json.loads(catalog.read_bytes())
    except (OSError, ValueError, RecursionError):
        return False
    if (not isinstance(marker, dict) or marker.get("format") != "cutrans.root/1"
            or not isinstance(table, dict) or table.get("format") != "cutrans.environment/1"
            or not isinstance(table.get("id"), str)
            or not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", table["id"])
            or type(table.get("revision")) is not int or not 0 <= table["revision"] <= maximum
            or len(table) != 7 + ("memberOrigins" in table)
            or not all(isinstance(table.get(k), dict)
                       for k in ("compositions", "assets", "folders", "plugins"))):
        return False
    if "memberOrigins" in table:
        origins = table["memberOrigins"]
        if not isinstance(origins, dict) or not origins:
            return False
        for number, choices in origins.items():
            if number not in table["compositions"] or not isinstance(choices, dict) or not choices:
                return False
            for slot, digest in choices.items():
                if (not re.fullmatch(r"/[^#]+#[a-zA-Z0-9_-]{1,64}", slot)
                        or not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest)):
                    return False
    # A crash or undo can leave unused numbers. Never assume compact numbering.
    issued = int(raw)
    return all(re.fullmatch(r"[1-9][0-9]{0,15}", key) and int(key) < issued
               for group in ("compositions", "assets") for key in table[group])


def compiled_session_plugin(rel, path, info):
    """A native module generated in a managed, temporary Cutrans user root."""
    if (len(rel.parts) < 2 or path.parent.name != "Cache" or info.st_size < 32
            or not re.fullmatch(r"[0-9a-f]{64}\.dylib", path.name)):
        return False
    root = path.parents[1] / "root.json"
    try:
        if regular(root).st_size > 4096:
            return False
        marker = json.loads(root.read_bytes())
        with path.open("rb") as stream:
            magic, cpu, _, kind = struct.unpack("<IIII", stream.read(16))
    except (OSError, ValueError, RecursionError, struct.error):
        return False
    return (isinstance(marker, dict) and marker.get("format") == "cutrans.root/1"
            and magic == 0xfeedfacf and cpu in (0x0100000c, 0x01000007) and kind == 6)


def session_output(rel, path, info):
    if stat.S_ISDIR(info.st_mode):
        return True
    for i, part in enumerate(rel.parts):
        if part.lower().endswith(".app"):
            app = Path("app", *rel.parts[i:])
            return stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and generated(app)
    return (stat.S_ISREG(info.st_mode) and info.st_nlink == 1
            and (rel.suffix.lower() in SESSION_TYPES or path.name == ".lock"
                 or environment_counter(rel, path, info)
                 or compiled_session_plugin(rel, path, info)))


def check_scratch(task, record=False):
    """Remember only files produced inside managed commands, not later edits.

    One fixed-size stamp per entry lives in the task and dies with it. The
    stamp is never a source of paths. It also allows moving files out safely.
    """
    parent = task / "scratch"
    device = directory(parent)[0]
    marker = task / SCRATCH_INDEX
    regular(marker)
    regular(task / MARKER)
    token = (task / MARKER).read_bytes()
    raw = marker.read_bytes()
    if not raw.startswith(token) or (len(raw) - len(token)) % 32:
        raise ValueError(f"临时测试现场登记不匹配，保留 {task}")
    known = set() if record else {raw[i:i+32] for i in range(len(token), len(raw), 32)}
    stamps, invalid = bytearray(token), None
    for path, info in walk(parent):
        rel = path.relative_to(parent)
        if info.st_dev != device or info.st_uid != os.getuid():
            raise ValueError(f"发现无法确认的测试文件或链接，保留 {path}")
        if not session_output(rel, path, info):
            # Keep the rest of a failed command's valid outputs registered.
            # After removing this unknown file the task can be retried.
            invalid = invalid or path
            continue
        identity = (str(rel), info.st_ino, info.st_mode)
        if not stat.S_ISDIR(info.st_mode):
            identity += (info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        stamp = hashlib.sha256(os.fsencode(repr(identity))).digest()
        if not record and stamp not in known:
            raise ValueError(f"测试命令以外新增或修改的内容请移出，保留 {path}")
        if record:
            stamps.extend(stamp)
    if record:
        temp = task / f".scratch-{uuid.uuid4().hex}"
        with temp.open("xb") as out:
            out.write(stamps)
        temp.replace(marker)
    if invalid:
        raise ValueError(f"发现无法确认的测试文件或链接，保留 {invalid}")


def cross_link_input(rel, path):
    """Check the output type as well as the Zig object-cache location."""
    if (len(rel.parts) != 5 or rel.parts[:3] not in (("cache", "global", "o"), ("cache", "local", "o"))
            or not re.fullmatch("[0-9a-f]{32}", rel.parts[3])):
        return False
    if rel.parts[1] == "local":
        # .obj may be a model. Only accept an x64 COFF object with a
        # section table, symbols and a correctly sized string table.
        if rel.suffix != ".obj":
            return False
        size = path.stat().st_size
        if size < 64:
            return False
        with path.open("rb") as f:
            cpu, sections, _, sym, count, opt, flags, first = struct.unpack("<HHIIIHH8s", f.read(28))
            strings = sym + count * 18
            if (cpu != 0x8664 or not sections or opt or flags or first.rstrip(b"\0") != b".text"
                    or sym < 20 + sections * 40 or not count or strings + 4 > size):
                return False
            f.seek(strings)
            return strings + int.from_bytes(f.read(4), "little") == size
    if rel.suffix == ".lib":
        # Fingerprints of reproducible 0.17.1 x86_64 import libraries.
        # Never accept arbitrary developer archives with the same suffix/name.
        known = {
            "kernel32.lib": "af30436069084e37ff46de216318cafdf13e860440a5d8852b82b463ba4586ee",
            "ntdll.lib": "a9e9a4eacaff6d5c186c514a8f27840df9de44c86de4dfbfe38dab0cae907cea",
        }
        return rel.name in known and file_digest(path) == known[rel.name]
    if rel.name == "all.map":
        return (path.stat().st_size < 65536 and
                bool(re.fullmatch(rb"(?:GLIBC_[0-9]+(?:\.[0-9]+)+ \{ \};\n)+", path.read_bytes())))
    if rel.name not in {"libc.so.6", "libdl.so.2", "libld.so.2", "libm.so.6",
                        "libpthread.so.0", "libresolv.so.2", "librt.so.1", "libutil.so.1"}:
        return False
    # Require both a matching assembler source and an ELF64 little-endian
    # shared object for a supported guest. Symlinks are rejected separately.
    if not (path.parent / (rel.name[3:].split(".")[0] + ".s")).is_file():
        return False
    with path.open("rb") as f:
        header = f.read(20)
    return (header[:7] == b"\x7fELF\x02\x01\x01" and header[16:18] == b"\x03\x00" and
            header[18:20] in (b"\xb7\x00", b"\x3e\x00"))


def runtime_probe(task, rel, path):
    """Zig cc may retain stdin from build_runtime.check_pair in its cache."""
    if (rel.parts[:-1] != ("cache", "local", "tmp")
            or not re.fullmatch(r"[0-9a-f]{32}-stdin\.c", rel.name)
            or path.stat().st_size > 64):
        return False
    # Never accept arbitrary C sources on the strength of a cache filename.
    # Require a matching compiler build record and one exact ABI probe.
    proof = RECORDS / task.name / "proof/compiler.json"
    if not proof.is_file():
        return False
    regular(proof)
    report = json.loads(proof.read_bytes())
    if (not isinstance(report, dict) or not isinstance(report.get("inputs"), dict)
            or report["inputs"].get("tools/build/build_runtime.py") != file_digest(ROOT / "tools/build/build_runtime.py")):
        return False
    data = path.read_bytes()
    for entry in ("ct_locate", "ct_service"):
        if data in {
            f"void *{entry}(void *c, const void *v) {{ return c; }}".encode(),
            f"void *{entry}(void *c) {{ return c; }}".encode(),
            f"void *{entry}(void *c, long i) {{ return c; }}".encode(),
            f"long {entry}(void *c, void *v) {{ return 1; }}".encode(),
            f"void *{entry}(void *c, void *v, ...) {{ return c; }}".encode(),
        }:
            return True
    return False


def preflight(task):
    if not shutil.rmtree.avoids_symlink_attacks:
        raise ValueError("本机不支持安全回收目录")
    if set(os.listdir(task)) != {MARKER, SCRATCH_INDEX, "cache", "build", "app", "scratch"}:
        raise ValueError(f"任务中有未托管的内容，先移出再验收 {task}")
    if set(os.listdir(task / "cache")) != {"local", "global"}:
        raise ValueError("缓存目录下有未托管的内容")
    check_proof(RECORDS / task.name / "proof")
    check_scratch(task)
    device = task.stat().st_dev
    for p, info in walk(task, skip=task / "scratch"):
        rel = p.relative_to(task)
        if rel.parts[0] in {MARKER, SCRATCH_INDEX}:
            continue
        if info.st_dev != device or info.st_uid != os.getuid() or p.suffix.lower() == ".cutpack":
            raise ValueError(f"保留未托管的内容 {p}")
        if stat.S_ISDIR(info.st_mode):
            continue
        if stat.S_ISLNK(info.st_mode):
            raise ValueError(f"保留无法核实的链接 {p}")
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError(f"保留未确认的文件 {p}")
        if not (generated(rel) or cross_link_input(rel, p) or runtime_probe(task, rel, p)
                or verified_translation(task, rel, p)):
            raise ValueError(f"发现未识别的文件，移出后再重试 {p}")
        if (rel.parts[:2] == ("build", "bin") and p.name not in {"cutrans", "test"}
                and not os.access(p, os.X_OK)):
            raise ValueError(f"保留非可执行文件 {p}")
    # Also catch a separately launched editor or test process which has no
    # inherited task lock. A failed probe must never count as an idle task.
    probe = subprocess.run(["/usr/sbin/lsof", "-nP", "-F0n", "-u", str(os.getuid())],
                           stdout=subprocess.PIPE, timeout=30, check=True)
    busy = b"n" + os.fsencode(task)
    if not probe.stdout or busy + b"/" in probe.stdout or busy + b"\0" in probe.stdout:
        raise ValueError(f"无法确认任务已空闲，请先关闭相关进程 {task}")


def execute(tasks, command, action):
    records = [RECORDS / task.name for task in tasks]
    with ExitStack() as held:
        # Hold every lock through verification and reclamation. A child
        # inherits the lock so an interrupted wrapper cannot orphan its build.
        locks = []
        for record in sorted(records):
            directory(record)
            fd = os.open(record, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            held.callback(os.close, fd)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            locks.append(fd)
        registered = [identity(t, r) for t, r in zip(tasks, records)]
        if action == "reattach":
            held.enter_context(dev_space.lease(ROOT))
            reattach(tasks[0], records[0], registered[0])
            return 0
        for task, record, meta in zip(tasks, records, registered):
            check(task, record, meta)
        if action == "audit":
            held.enter_context(dev_space.lease(ROOT))
            preflight(tasks[0])
            print(f"回收预检通过，全部内容仍保留 {tasks[0].name}")
            return 0
        final = action == "finish"
        verification = final and Path(command[0]).name != "zig"
        locks.append(held.enter_context(dev_space.building(ROOT, verification=verification)))
        step = "finish" if final else "run"
        log = f"{step}-{time.time_ns()}.log"
        proof = records[0] / "proof"

        def report(state, **extra):
            for record, meta in zip(records, registered):
                if directory(record) == meta["directories"][-2]:
                    status(record, state, proof, log, **extra)

        report("verifying" if final else "running")
        try:
            code = run_command(tasks, command, final, locks, log, proof)
        except (KeyboardInterrupt, ValueError, OSError, subprocess.SubprocessError) as exc:
            report("failed", reason=str(exc) or "中断")
            raise
        if code or not final:
            report("failed" if code else "active", exit=code)
            return code

        # A successful command and a successful cleanup are two distinct
        # outcomes. Check the entire batch before removing its first member.
        report("retained", exit=0)
        try:
            for task, record, meta in zip(tasks, records, registered):
                check(task, record, meta)
                preflight(task)
        except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
            report("retained", exit=0, reason=str(exc))
            raise
        for task, record, meta in zip(tasks, records, registered):
            check(task, record, meta)
            shutil.rmtree(task)
            status(record, "recycled", proof, log, exit=0)
            print(f"已验收并回收 {task.name}，记录保留在 {record}")
        return 0


def list_tasks():
    if not os.path.lexists(TASKS):
        return
    directory(TASKS)
    for task in sorted(TASKS.iterdir()):
        # Report abandoned or unregistered directories without adopting them.
        record = RECORDS / task.name
        state = "未登记或记录不完整"
        try:
            if NAME.fullmatch(task.name):
                directory(record)
                check(task, record, identity(task, record))
                path = record / "status.json"
                if stat.S_ISREG(path.lstat().st_mode):
                    state = json.loads(path.read_text())["state"]
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            pass
        print(f"{task.name}\t{state}")


def main():
    actions = ("list", "space", "maintain", "releases", "start", "run", "build", "audit", "reattach", "finish")
    parser = argparse.ArgumentParser(description="开发任务与验收后回收",
                                    epilog="start NAME · run NAME -- COMMAND ... · build NAME [参数] · "
                                           "audit NAME · reattach NAME（仅设备号改变时） · "
                                           "finish NAME [NAME ...] --merged -- COMMAND ... · "
                                           "space 查看用量 · maintain 按阈值回收 · releases 查看发行依赖")
    parser.add_argument("action", choices=actions)
    parser.add_argument("args", nargs=argparse.REMAINDER)
    opts = parser.parse_args()
    action, args = opts.action, opts.args
    if action == "releases":
        from maintenance import dev_releases
        return dev_releases.main(args)
    if action in ("space", "maintain"):
        if args:
            parser.error(f"{action} 不接受参数")
        if action == "maintain" and not dev_space.maintain(ROOT):
            print("主工程仍有任务在使用，已延后回收。")
        dev_space.summary(ROOT)
        return 0
    if action == "list":
        if args:
            parser.error("list 不接受参数")
        list_tasks()
        return 0
    if action == "finish":
        split = args.index("--merged") if "--merged" in args else 0
        if not split or args[split+1:split+2] != ["--"] or not args[split+2:]:
            parser.error("finish NAME [NAME ...] --merged -- COMMAND ...")
        names, command = args[:split], args[split+2:]
    else:
        names, command = args[:1], args[1:]
        if action == "run":
            if command[:1] != ["--"] or len(command) == 1:
                parser.error("run NAME -- COMMAND ...")
            command = command[1:]
        elif action == "build":
            command = ["zig", "build", *command]
        elif command:
            parser.error(f"{action} NAME")
    if not names or not all(NAME.fullmatch(name) for name in names):
        parser.error("请用字母或数字开头的任务名，可含 . _ -，最长 80 字符")
    if len(set(names)) != len(names):
        parser.error("同一任务不能重复验收")
    if os.environ.get("CUTRANS_TASK_DIR"):
        parser.error("请从主工程环境调用任务工具，避免嵌套托管")
    for path in (LOCAL, TASKS, RECORDS):
        if action == "start":
            path.mkdir(mode=0o700, exist_ok=True)
        directory(path)
    if action == "start":
        start(TASKS / names[0], RECORDS / names[0])
        return 0
    return execute([TASKS / name for name in names], command, action)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, subprocess.SubprocessError, RuntimeError) as error:
        sys.exit(f"开发任务未完成。{error}")
