"""Keep the repository's Zig outputs bounded without touching user or release data."""
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
GIB = 1024**3
HIGH, TARGET, RESERVE = 25 * GIB, 10 * GIB, 30 * GIB
HASH = re.compile(r"[0-9a-f]{32}")
PRODUCTS = {"cutrans", "test", "ct-reference", "build", "configurer", "builtin.zig", "dependencies.zig",
            "interpreter_catalog.zig", "options.zig"}
EXTENSIONS = {".ll", ".bc", ".o", ".a", ".d", ".dylib", ".cti", ".ctp", ".ctm", ".wasm"}


def available(root):
    return shutil.disk_usage(root).free


def check(root):
    free = available(root)
    if free < RESERVE:
        raise ValueError(f"磁盘仅余 {free/GIB:.2f} GiB，低于 {RESERVE/GIB:g} GiB，暂停新构建。"
                         "请先检查 dev_task.py space 和 list，保留作品、验收资料及历史版本。")


def usage(root):
    cache = root / ".zig-cache"
    if not os.path.lexists(cache):
        return 0
    directory(cache, root.stat().st_dev)
    # du does not follow links. Account for allocated blocks, including
    # unknown content, but never use its output as a list of deletion paths.
    return int(subprocess.check_output(["/usr/bin/du", "-sk", str(cache)]).split()[0]) * 1024


def summary(root):
    print(f"磁盘可用 {available(root)/GIB:.2f} GiB，开工下限 {RESERVE/GIB:g} GiB。"
          f"主工程 .zig-cache 占用 {usage(root)/GIB:.2f} GiB，"
          f"超过 {HIGH/GIB:g} GiB 时空闲回收到约 {TARGET/GIB:g} GiB。")


def directory(path, device):
    st = path.lstat()
    if (not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_dev != device
            or path.resolve(strict=True) != path):
        raise ValueError(f"拒绝接管目录或链接 {path}")
    return st.st_ino


def idle(cache):
    # Protect processes outside this tool as well. On probe failure no
    # object may be removed. Managed compilers additionally hold a lease.
    processes = subprocess.check_output(["/bin/ps", "-A", "-o", "comm="], timeout=15)
    if not processes or any(os.path.basename(p.strip()) == b"zig" for p in processes.splitlines()):
        return False
    files = subprocess.check_output(["/usr/sbin/lsof", "-nP", "-F0n", "-u", str(os.getuid())], timeout=30)
    path = b"n" + os.fsencode(cache)
    return b"n/" in files and path + b"/" not in files and path + b"\0" not in files


def regular(st, device):
    return (stat.S_ISREG(st.st_mode) and st.st_dev == device and st.st_nlink == 1
            and st.st_uid == os.getuid())


def stamp(st):
    return st.st_dev, st.st_ino, st.st_size, st.st_ctime_ns, st.st_mode


def bucket(folder, device, protect_host):
    # Admit a complete, recognizable output group or skip it as a whole.
    # Record the approved entries, never recursively delete a path by name.
    files, dirs = [], []
    total = newest = 0
    todo = [folder]
    while todo:
        here = todo.pop()
        dirs.append((here, directory(here, device)))
        for path in here.iterdir():
            st = path.lstat()
            if stat.S_ISDIR(st.st_mode) and here == folder and path.name in {"formats", "cti"}:
                todo.append(path)
                continue
            if (not regular(st, device) or (path.name not in PRODUCTS and path.suffix not in EXTENSIONS)
                    or (protect_host and path.name in {"cutrans", "libcutrans-workspace.dylib"})):
                return None
            files.append((path, stamp(st)))
            total += st.st_blocks * 512
            newest = max(newest, st.st_mtime_ns)
    return newest, total, files, dirs


def unlink_known(files):
    for path, identity in files:
        if path.resolve(strict=True) != path or stamp(path.lstat()) != identity:
            raise ValueError(f"缓存检查期间有变动，停止回收 {path}")
        path.unlink()


def prune(root, used, free):
    cache = root / ".zig-cache"
    device = root.stat().st_dev
    outputs, headers = cache / "o", cache / "h"
    if not os.path.lexists(outputs):
        return
    directory(cache, device)
    directory(outputs, device)
    # A pending paired host can rely on the original binary for verification.
    tasks = root / ".local/tasks"
    protect = tasks.exists() and any(tasks.glob("*/build/build-*"))
    groups = []
    for path in outputs.iterdir():
        if HASH.fullmatch(path.name):
            group = bucket(path, device, protect)
            if group and group[1]:
                groups.append(group)
    if not groups:
        return
    # Zig's h/ keys are input digests, not the names in o/. Invalidate the
    # generated manifests first so a cancelled trim cannot leave false hits.
    manifests, allocated = [], 0
    if os.path.lexists(headers):
        directory(headers, device)
        for path in headers.iterdir():
            if HASH.fullmatch(path.name):
                st = path.lstat()
                if not regular(st, device):
                    raise ValueError(f"缓存索引不安全，保留 {path}")
                manifests.append((path, stamp(st)))
                allocated += st.st_blocks * 512
    if not idle(cache):
        print("Zig 或主缓存仍在使用，延后回收。", file=sys.stderr)
        return
    unlink_known(manifests)
    goal = min(TARGET, max(0, used - max(0, RESERVE - free)))
    remaining = used - allocated
    count = 0
    for _, size, files, dirs in sorted(groups, key=lambda item: item[0]):
        if remaining <= goal and (free >= RESERVE or available(root) >= RESERVE):
            break
        for path, ino in dirs:
            if directory(path, device) != ino:
                raise ValueError(f"缓存目录已改变，停止回收 {path}")
        unlink_known(files)
        for path, _ in reversed(dirs):
            path.rmdir()
        count += 1
        remaining -= size
    now = usage(root)
    print(f"主缓存已回收 {count} 组，{used/GIB:.2f} → {now/GIB:.2f} GiB。"
          f"磁盘可用 {available(root)/GIB:.2f} GiB。", file=sys.stderr)
    if now > HIGH:
        print("仍有无法确认或验收要用的文件，已保留。", file=sys.stderr)


@contextmanager
def lease(root, exclusive=False):
    # A directory descriptor remains valid across object-cache replacement.
    # Never upgrade an inherited shared lock while a child may still hold it.
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if exclusive:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield None
                return
        else:
            fcntl.flock(fd, fcntl.LOCK_SH)
        yield fd
    finally:
        os.close(fd)


def maintain(root):
    with lease(root, exclusive=True) as fd:
        if fd is None:
            return False
        free = available(root)
        used = usage(root)
        if used > HIGH or (free < RESERVE and used):
            prune(root, used, free)
        return True


@contextmanager
def building(root, *, verification=False):
    maintain(root)
    try:
        with lease(root) as fd:
            # A non-build acceptance can free the isolated task itself.
            # Compiler entry points still check independently in this mode.
            if not verification:
                check(root)
            yield fd
    finally:
        # Even failed builds can leave large intermediates. Do not mask
        # their exit status, or change the result of a completed acceptance.
        try:
            maintain(root)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            print(f"主缓存自动回收未完成。{exc}", file=sys.stderr)


def main(args):
    if args == ["check"]:
        check(ROOT)
        return 0
    if args[:1] != ["--"] or len(args) < 2:
        raise ValueError("用法 python3 -B tools/dev_space.py -- 命令 [参数]")
    with building(ROOT) as fd:
        env = dict(os.environ, CUTRANS_BUILD_GUARD=str(ROOT))
        return subprocess.call(args[1:], env=env, pass_fds=(fd,))


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        sys.exit(f"构建前检查失败。{exc}")
