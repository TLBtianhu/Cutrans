#!/usr/bin/env python3
"""仓库底层工具与参考下载器。日常从作者 dist 发布和导出离线包请用 tools/plugins/publish.py。

一个仓库就是一个静态文件夹，可以原样上传到网站、Hugging Face 或魔塔。

  check 仓库                                       逐个对象核对大小和摘要
  serve 仓库 [--port 8780] [--slow 5] [--drop 0.1]  本机模拟服务器，可以限速和掉线
  get   数据目录 包名… --source 源 [--source 源]    参考下载器，和应用用同一套规则

源可以写文件夹、http(s) 地址、hf:用户/仓库、hf-mirror:用户/仓库、ms:用户/仓库。"""
import argparse, base64, hashlib, json, lzma, os, platform, random, re, shutil, sys, tempfile, threading, time, urllib.error, urllib.request, subprocess, uuid
from concurrent.futures import ThreadPoolExecutor
from http.client import IncompleteRead
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

FORMAT = "cutrans.repository/2"
ABI = 49
DECLARATIONS = ("requires", "services", "uses")
PLATFORMS = {"aarch64-macos", "aarch64-linux-gnu", "x86_64-linux-gnu", "x86_64-windows-msvc"}
TARGETS = PLATFORMS | {"any", "portable64"}
CHUNK = 32 << 20
NAME = re.compile(r"[A-Za-z][A-Za-z0-9._-]{0,179}")
HOSTS = {"hf": "https://huggingface.co/datasets/{}/resolve/main", "hf-mirror": "https://hf-mirror.com/datasets/{}/resolve/main",
         "ms": "https://www.modelscope.cn/datasets/{}/resolve/master"}
sha = lambda data: hashlib.sha256(data).hexdigest()
encode = lambda value: (json.dumps(value, ensure_ascii=False, indent=1) + "\n").encode()


class Problem(Exception):
    pass


def supports(target):
    if target == "any":
        return True
    machine = platform.machine().lower()
    arch = {"arm64": "aarch64", "amd64": "x86_64"}.get(machine, machine)
    system = {"Darwin": "macos", "Linux": "linux-gnu", "Windows": "windows-msvc"}.get(platform.system())
    if system == "linux-gnu" and platform.libc_ver()[0] != "glibc":
        return False
    native = f"{arch}-{system}"
    return (native in PLATFORMS and sys.maxsize == 2**63 - 1 and sys.byteorder == "little"
            and target in (native, "portable64"))


def whole(archive, attached):
    """Manifest and code speak for themselves. Attached files join in by name order."""
    return sha((archive + "".join(attached)).encode()) if attached else archive


def attached(root):
    """Files of a folder in the one order that counts, that of their names in UTF-8."""
    found = [f for f in root.rglob("*") if f.is_file() and f.name != ".DS_Store"]
    return sorted(found, key=lambda f: f.relative_to(root).as_posix().encode())


def write(path, data):
    """Readers see the old file or the new one, never half of it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # Two different packages can publish identical objects concurrently.
    tmp = path.with_name("." + uuid.uuid4().hex + ".tmp")
    try:
        with tmp.open("xb") as f:
            f.write(data), f.flush(), os.fsync(f.fileno())
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


# ---- 发布 ----

def objects(repo, path):
    """Cut a file into parts. Each is stored once under its own digest."""
    parts, whole = [], hashlib.sha256()
    with path.open("rb") as f:
        while (raw := f.read(CHUNK)) or not parts:
            whole.update(raw)
            small = lzma.compress(raw, check=lzma.CHECK_CRC32, preset=6)
            # Model weights do not get smaller. Then unpacking is wasted time.
            codec, data = ("xz", small) if len(small) < len(raw) * .97 else ("raw", raw)
            name = sha(data)
            target = repo / "objects" / name[:2] / name
            if not target.exists():
                write(target, data)
            elif sha(target.read_bytes()) != name:
                raise Problem(f"{path} 对应的已有对象损坏 {name}")
            parts.append(dict(object=name, bytes=len(data), codec=codec, size=len(raw)))
            if len(raw) < CHUNK:
                break
    return dict(path="", size=path.stat().st_size, sha256=whole.hexdigest(), parts=parts)


def load(repo):
    path = repo / "index.json"
    if not path.exists():
        return dict(format=FORMAT, serial=0, packages=[])
    return parse_index(path.read_bytes())


def parse_index(raw):
    index = json.loads(raw)
    if (not isinstance(index, dict) or index.get("format") != FORMAT
            or type(index.get("serial")) is not int or index["serial"] < 1
            or not isinstance(index.get("packages"), list)):
        raise Problem("仓库格式不符")
    names = set()
    for row in index["packages"]:
        name = row.get("name") if isinstance(row, dict) else None
        if not isinstance(name, str) or not NAME.fullmatch(name) or name in names:
            raise Problem(f"仓库包名无效或重复 {name}")
        names.add(name)
    return index


def check_links(name, row):
    if not isinstance(row, dict):
        raise Problem(f"{name} 的索引项无效")
    for field in DECLARATIONS:
        entries = row.get(field)
        if (not isinstance(entries, list) or not all(isinstance(item, str) and NAME.fullmatch(item) for item in entries)
                or len(entries) != len(set(entries))):
            raise Problem(f"{name} 的 {field} 声明无效")
    choices = row.get("installWith")
    if not isinstance(choices, dict) or any(key not in row["uses"] or not isinstance(value, str) or not NAME.fullmatch(value)
                                            for key, value in choices.items()):
        raise Problem(f"{name} 的安装预设与服务需求不符")


def check_catalogue(entries):
    # A provider update can invalidate a previous recommendation even if
    # the consumer is not in the batch being published.
    for name, fields in entries.items():
        check_links(name, fields)
    for name, fields in entries.items():
        for service, provider in fields["installWith"].items():
            if provider not in entries or service not in entries[provider]["services"]:
                raise Problem(f"{name} → {service} 没有对应的推荐实现 {provider}")


def provider_choices():
    def unique(items):
        result = dict(items)
        if len(result) != len(items):
            raise ValueError("重复服务")
        return result

    try:
        pins = json.loads(os.getenv("CUTRANS_PROVIDERS", "{}"), object_pairs_hook=unique)
    except (TypeError, ValueError, RecursionError) as exc:
        raise Problem("InvalidProviders · CUTRANS_PROVIDERS") from exc
    if not isinstance(pins, dict) or not all(NAME.fullmatch(k) and isinstance(v, str) and NAME.fullmatch(v)
                                              for k, v in pins.items()):
        raise Problem("InvalidProviders · CUTRANS_PROVIDERS")
    return pins


def commit(repo, pending):
    """Finish all writes before replacing details. Keep the previous index usable on I/O failure."""
    with tempfile.TemporaryDirectory(dir=repo) as folder:
        stage = Path(folder)
        previous, ready = {}, {}
        for i, (path, data) in enumerate(pending.items()):
            ready[path] = stage / str(i)
            write(ready[path], data)
            if path.exists():
                previous[path] = stage / (str(i) + ".old")
                shutil.copyfile(path, previous[path])
        replaced = []
        try:
            for path in pending:
                path.parent.mkdir(exist_ok=True)
                ready[path].replace(path)
                replaced.append(path)
        except BaseException:
            for path in reversed(replaced):
                if path in previous:
                    previous[path].replace(path)
                else:
                    path.unlink(missing_ok=True)
            raise


def publish(repo, items, presets=None, *, expected=None):
    """items: (manifest, digest, platform, group, [(path in package, file)])"""
    index, changed = load(repo), []
    rows = {row["name"]: row for row in index["packages"]}
    presets = presets or {}
    links, pending = {}, {}
    for manifest, digest, target, *_ in items:
        name = manifest["name"]
        if target not in TARGETS:
            raise Problem(f"{name} 的平台无效 {target}")
        if name in rows and rows[name]["digest"] == digest and rows[name]["platform"] != target:
            raise Problem(f"{name} 的同一份内容不能更换平台")
        links[name] = {key: manifest.get(key, []) for key in DECLARATIONS}
        links[name]["installWith"] = presets.get(name, {})
    check_catalogue({**rows, **links})
    fresh = [i for i in items if i[0]["name"] not in rows or rows[i[0]["name"]]["digest"] != i[1]]
    with ThreadPoolExecutor(8) as pool:
        stored = {f: pool.submit(objects, repo, f) for f in dict.fromkeys(f for i in fresh for _, f in i[4])}
        stored = {f: job.result() for f, job in stored.items()}
    # The author can start a new build while payloads are being compressed.
    if expected is not None:
        for path, entry in stored.items():
            if entry["sha256"] != expected[path]:
                raise Problem(f"发布时构建产物发生变化 {path}")
    for manifest, digest, platform, group, files in fresh:
        name = manifest["name"]
        details = repo / "packages" / (name + ".json")
        past = json.loads(details.read_bytes())["releases"] if details.exists() else []
        entry = dict(release=max([r["release"] for r in past], default=0) + 1, platform=platform, digest=digest,
                     **links[name], files=[dict(stored[f], path=p) for p, f in files])
        data = encode(dict(name=name, releases=[entry, *past]))
        pending[details] = data
        total = lambda key: sum(p[key] for f in entry["files"] for p in f["parts"])
        kind = "composition" if "projection" in manifest else "editor" if manifest.get("editors") or manifest.get("player") else "shared"
        rows[name] = dict(name=name, title=manifest["title"], description=manifest.get("description", ""), icon=manifest.get("icon", ""), group=group,
                          kind=kind, platform=platform, release=entry["release"], digest=digest, **links[name],
                          bytes=total("bytes"), size=total("size"), details=sha(data))
        changed.append(name)
    # Recommending a different implementation doesn't change the package.
    # Keep the same release and digest, update only its catalogue metadata.
    for name, fields in links.items():
        row = rows[name]
        if row["installWith"] == fields["installWith"]:
            continue
        details = repo / "packages" / (name + ".json")
        data = json.loads(details.read_bytes())
        current = next(r for r in data["releases"] if r["release"] == row["release"])
        current["installWith"] = row["installWith"] = fields["installWith"]
        pending[details] = encode(data)
        row["details"] = sha(pending[details])
        changed.append(name)
    if changed:
        # The index goes last. Until then nobody learns of the new objects.
        pending[repo / "index.json"] = encode(dict(format=FORMAT, serial=index["serial"] + 1, packages=[rows[n] for n in sorted(rows)]))
        commit(repo, pending)
    return changed


def read_archive(path, *, raw=None):
    """A package receipt must refer to the current ABI and the actual code."""
    try:
        archive = json.loads(path.read_bytes() if raw is None else raw)
        if not isinstance(archive, dict) or set(archive) != {"manifest", "bitcode", "sha256"}:
            raise ValueError("包结构不符")
        manifest = json.loads(archive["manifest"])
        if not isinstance(manifest, dict) or not NAME.fullmatch(manifest.get("name", "")):
            raise ValueError("包名无效")
        if "installWith" in manifest:
            raise ValueError("installWith 只能出现在安装目录，不能写入插件清单")
        if type(manifest.get("abi")) is not int or manifest["abi"] != ABI:
            raise ValueError(f"需要整数 ABI {ABI}")
        code = base64.b64decode(archive["bitcode"], validate=True)
    except (TypeError, ValueError) as exc:
        raise Problem(f"{path} · {exc}") from exc
    if archive["sha256"] != sha(archive["manifest"].encode() + b"\0" + code):
        raise Problem(f"{path} 位码与包内摘要不一致")
    return manifest, archive


def verify_receipt(folder, note, release=None):
    """Check the same package identity for local installs and repository downloads."""
    fields = {"name", "release", "digest", "files", "requires"}
    if fields != set(note):
        raise Problem(f"{folder} 的收据不符，字段差异 {sorted(fields ^ set(note))}")
    archive_name = note["name"] + ".cti"
    listed = {f["path"]: f for f in note["files"]}
    if archive_name not in listed or len(note["files"]) != len(listed):
        raise Problem(f"{folder} 的收据不符")
    manifest, archive = read_archive(folder / archive_name)
    hashes = [listed[name]["sha256"] for name in sorted(listed) if name != archive_name]
    if (manifest["name"] != note["name"] or manifest.get("requires", []) != note["requires"]
            or note["digest"] != whole(archive["sha256"], hashes)):
        raise Problem(f"{folder} 的名称、依赖或整包摘要与收据不符")
    if release and any(manifest.get(key, []) != release[key] for key in DECLARATIONS):
        raise Problem(f"{folder} 的声明与仓库不符")


def archive_target(path, archive):
    # Publishing needs the SDK's LLVM reader. Downloading requires no compiler.
    sdk = os.environ.get("CUTRANS_TEST_SDK", str(Path(__file__).resolve().parents[2] / "sdk"))
    if sdk not in sys.path:
        sys.path.append(sdk)
    import bundle
    try:
        code = base64.b64decode(archive["bitcode"], validate=True)
        return bundle.identify(code) if code else "any"
    except (OSError, ValueError) as exc:
        raise Problem(f"{path} · 无法确认位码目标 · {exc}") from exc


def groups(manifests):
    """Categories are for browsing the catalogue only."""
    titles = dict(image="画面", audio="声音", av="音画")
    formats = {k: v for m in manifests.values() for k, v in m.get("formats", {}).items()}
    uses, result = {}, {}
    for m in manifests.values():
        uses[m.get("projection")] = uses.get(m.get("projection"), 0) + 1
    for name, m in manifests.items():
        out = m.get("projection")
        present = formats.get(out, {}).get("present", "opaque")
        group = titles.get(present) or (manifests[out]["title"] if out in manifests and uses[out] >= 4 else "图层、分轨与数据" if out else "")
        if not out and m.get("services"):
            group = "编辑入口与服务"
        result[name] = group
    return result


def releases(repo, row):
    name = row["name"]
    raw = (repo / "packages" / (name + ".json")).read_bytes()
    if sha(raw) != row["details"]:
        raise Problem(name + " 的详情与目录不符")
    details = json.loads(raw)
    history = details["releases"]
    keys = (*DECLARATIONS, "installWith", "platform", "digest", "release")
    if details["name"] != name or not history or any(row.get(key) != history[0].get(key) for key in keys):
        raise Problem(name + " 的最新声明与目录不符")
    for release in history:
        check_release(name, release)
    return history


def check_release(name, release):
    check_links(name, release)
    if release.get("platform") not in TARGETS:
        raise Problem(f"{name} 的平台无效 {release.get('platform')}")
    if (type(release.get("release")) is not int or release["release"] < 1
            or not re.fullmatch("[0-9a-f]{64}", release["digest"])):
        raise Problem(f"{name} 的版本号或整包摘要无效")
    paths = set()
    for f in release["files"]:
        rel = f["path"]
        if (rel in paths or ".." in Path(rel).parts or "\\" in rel or Path(rel).as_posix() != rel
                or not (rel == name + ".cti" or rel.startswith("files/"))):
            raise Problem(f"{name} 包里有越界或重复路径 {rel}")
        paths.add(rel)
        if (not f["parts"] or not re.fullmatch("[0-9a-f]{64}", f["sha256"])
                or any(not re.fullmatch("[0-9a-f]{64}", p["object"]) or p["codec"] not in ("raw", "xz")
                       or not 0 <= p["bytes"] <= CHUNK or not 0 <= p["size"] <= CHUNK for p in f["parts"])
                or sum(p["size"] for p in f["parts"]) != f["size"]):
            raise Problem(f"{name} 的分块无效 {rel}")
    if name + ".cti" not in paths:
        raise Problem(f"{name} 缺少 CTI")


def verify_file(repo, name, entry, seen=None):
    """Reconstruct CTIs only. Attached media are checked one chunk at a time."""
    h, size, chunks = hashlib.sha256(), 0, []
    for p in entry["parts"]:
        key = p["object"]
        body = (repo / "objects" / key[:2] / key).read_bytes()
        if len(body) != p["bytes"] or sha(body) != key or p["codec"] not in ("xz", "raw"):
            raise Problem(f"{name} 的对象损坏 {key}")
        if seen is not None:
            seen[key] = len(body)
        raw = lzma.decompress(body) if p["codec"] == "xz" else body
        if len(raw) != p["size"]:
            raise Problem(f"{name} 的分块大小不符 {key}")
        h.update(raw)
        size += len(raw)
        if entry["path"] == name + ".cti":
            chunks.append(raw)
    if h.hexdigest() != entry["sha256"] or size != entry["size"]:
        raise Problem(f"{name} 的文件与发行记录不符 {entry['path']}")
    return b"".join(chunks)


def release_manifest(repo, name, release, seen=None):
    files = {f["path"]: f for f in release["files"]}
    cti = name + ".cti"
    raw = verify_file(repo, name, files.pop(cti), seen)
    manifest, archive = read_archive(cti, raw=raw)
    digest = whole(archive["sha256"], [files[key]["sha256"] for key in sorted(files)])
    if (digest != release["digest"] or manifest["name"] != name
            or any(manifest.get(key, []) != release[key] for key in DECLARATIONS)):
        raise Problem(f"{name} 的清单或整包摘要与发行记录不符")
    if seen is not None:
        for f in files.values():
            verify_file(repo, name, f, seen)
    return manifest


def check(o):
    index, seen = load(o.repo), {}
    check_catalogue({row["name"]: row for row in index["packages"]})
    for row in index["packages"]:
        for release in releases(o.repo, row):
            release_manifest(o.repo, row["name"], release, seen)
    most = max((sum(1 for _ in d.iterdir()) for d in (o.repo / "objects").iterdir() if d.is_dir()), default=0)
    print(f"第 {index['serial']} 次发布，{len(index['packages'])} 个包，{len(seen)} 个对象，{sum(seen.values()) / 1048576:.1f} MiB，单个文件夹最多 {most} 个文件")


# ---- 模拟服务器 ----

def serve(repo, port=8780, slow=0, drop=0.0, bad=(), quiet=False, *, cutoff=None):
    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *a):
            super().__init__(*a, directory=str(repo))

        def log_message(self, *a):
            if not quiet:
                super().log_message(*a)

        def do_HEAD(self):
            self.do_GET(head=True)

        def do_GET(self, head=False):
            path = Path(self.translate_path(self.path))
            relative = path.relative_to(repo).as_posix()
            allowed = (relative == "index.json" or re.fullmatch(r"packages/[a-zA-Z][a-zA-Z0-9_.-]{0,179}\.json", relative)
                       or re.fullmatch(r"objects/[0-9a-f]{2}/[0-9a-f]{64}", relative))
            if not allowed or not path.is_file() or path.resolve() != repo.resolve() / relative:
                return self.send_error(404)
            body, start = path.read_bytes(), 0
            if path.name in bad:
                body = bytes([body[0] ^ 1]) + body[1:]
            if m := re.fullmatch(r"bytes=(\d+)-", self.headers.get("Range", "")):
                start = min(int(m[1]), len(body))
            self.send_response(206 if start else 200)
            self.send_header("Content-Length", str(len(body) - start))
            self.end_headers()
            if head:
                return
            cut = random.uniform(.1, .9) * (len(body) - start) if len(body) > 65536 and random.random() < drop else None
            if cutoff is not None:
                # A caller can replay a specific interruption, including a short JSON response.
                limit = cutoff(relative, start)
                if limit is not None:
                    body = body[:start + limit]
            for at in range(start, len(body), 65536):
                if cut is not None and at - start > cut:
                    self.connection.close()
                    return
                self.wfile.write(body[at:at + 65536])
                if slow:
                    time.sleep(65536 / (slow * 1048576))

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.handle_error = lambda *a: None
    return server


# ---- 参考下载器 ----

class Manager:
    """未装 → 排队 → 下载 → 核对 → 就位 → 可用. Every step can be repeated."""

    def __init__(self, home, sources, say=lambda text: None):
        self.home, self.say, self.lock = Path(home), say, threading.Lock()
        self.packages, self.parts = self.home / "Packages", self.home / "Downloads"
        self.sources = [self.address(s) for s in sources]
        self.fetched = self.reused = 0

    @staticmethod
    def address(text):
        kind, _, rest = text.partition(":")
        return HOSTS[kind].format(rest) if kind in HOSTS else text.rstrip("/")

    def read(self, source, path, start=0):
        if not source.startswith("http"):
            with open(Path(source) / path, "rb") as f:
                f.seek(start)
                yield from iter(lambda: f.read(1 << 20), b"")
            return
        request = urllib.request.Request(f"{source}/{path}", headers={"User-Agent": "Cutrans", **({"Range": f"bytes={start}-"} if start else {})})
        if not start and path.endswith(".json"):
            # A sized read can silently return a partial body. Read metadata in full so
            # HTTP detects truncation, and restart it as a unit in case the index changed.
            attempts = 3
            for attempt in range(attempts):
                try:
                    with urllib.request.urlopen(request, timeout=30) as r:
                        data = r.read()
                except (IncompleteRead, ConnectionResetError) as exc:
                    if attempt + 1 == attempts:
                        raise Problem(f"{path} 传输连续中断 {attempts} 次") from exc
                    continue
                yield data
                return
        with urllib.request.urlopen(request, timeout=30) as r:
            if start and r.status != 206:
                raise Problem("这个源不支持续传")
            yield from iter(lambda: r.read(1 << 20), b"")

    def index(self):
        """The newest catalogue any source has. A stale mirror cannot win."""
        found, why = [], []
        for s in self.sources:
            try:
                found.append(parse_index(b"".join(self.read(s, "index.json"))))
            except (json.JSONDecodeError, UnicodeDecodeError) as e:
                why.append(f"{s} 索引 JSON 格式错误 {e}")
            except OSError as e:
                why.append(f"{s} 连不上或无法读取 {e}")
            except Exception as e:
                why.append(f"{s} {e}")
        if not found:
            raise Problem("未取得有效的仓库索引\n" + "\n".join(why))
        return max(found, key=lambda v: v["serial"])

    def verified(self, path, digest):
        for s in self.sources:
            try:
                raw = b"".join(self.read(s, path))
                if sha(raw) == digest:
                    return raw
            except Exception:
                continue
        raise Problem("取不到 " + path)

    def part(self, p):
        done, partial = self.parts / p["object"], self.parts / (p["object"] + ".part")
        if done.exists():
            if done.stat().st_size == p["bytes"] and sha(done.read_bytes()) == p["object"]:
                return done
            done.unlink()
        # A slow line that keeps moving is never given up. Four rounds over all
        # sources without a single new byte are.
        best = attempt = 0
        while attempt < 4:
            attempt += 1
            for s in self.sources:
                try:
                    have = partial.stat().st_size if partial.exists() else 0
                    if have > best:
                        best, attempt = have, 0
                    if not partial.exists() or have < p["bytes"]:
                        with partial.open("ab") as f:
                            for block in self.read(s, f"objects/{p['object'][:2]}/{p['object']}", have):
                                f.write(block)
                                with self.lock:
                                    self.fetched += len(block)
                    if partial.stat().st_size < p["bytes"]:
                        continue
                    if partial.stat().st_size == p["bytes"] and sha(partial.read_bytes()) == p["object"]:
                        partial.replace(done)
                        return done
                    # Wrong content. Start over, preferably somewhere else.
                    partial.unlink()
                except (OSError, Problem, urllib.error.URLError):
                    continue
            time.sleep(.05 * 2 ** attempt)
        raise Problem("下载失败 " + p["object"][:12])

    def place(self, name, release):
        return self.packages / name / f"{release['release']}-{release['digest'][:8]}"

    def local(self, name, release):
        """What earlier releases of this package already brought along."""
        found = {}
        needed = {f["sha256"]: f["size"] for f in release["files"]}
        for note in (self.packages / name).glob("*/package.json"):
            for f in json.loads(note.read_bytes())["files"]:
                path, digest = note.parent / f["path"], f["sha256"]
                if (digest not in needed or digest in found or not path.is_file()
                        or path.resolve() != note.parent.resolve() / f["path"]
                        or Path(f["path"]).is_absolute() or path.stat().st_size != needed[digest]):
                    continue
                # The receipt describes the original install, not today's bytes.
                h = hashlib.sha256()
                with path.open("rb") as src:
                    for chunk in iter(lambda: src.read(1 << 20), b""):
                        h.update(chunk)
                if h.hexdigest() == digest:
                    found[digest] = path
        return found

    def available_services(self, disabled, pins):
        """Read only the active CTI for each name, never the attached media."""
        newest, entries = {}, {}
        for path in self.packages.glob("*/*/package.json"):
            note = json.loads(path.read_bytes())
            name = path.parent.parent.name
            rank = (note["release"], note["digest"])
            if rank <= newest.get(name, (0, "")):
                continue
            try:
                manifest, _ = read_archive(path.parent / (name + ".cti"))
            except (Problem, OSError):
                continue
            if manifest["name"] == name and note["name"] == name:
                entries[name], newest[name] = manifest, rank

        def valid(name, stack):
            if name in stack or name not in entries:
                return False
            return all(valid(dep, stack | {name}) for dep in entries[name].get("requires", []))

        candidates = [(service, name) for name, m in entries.items() if m.get("services")
                      and name not in disabled and valid(name, set()) for service in m["services"]
                      if pins.get(service, name) == name]
        available = set()
        while True:
            ready = {s for s, _ in available}
            more = {(s, n) for s, n in candidates if ready.issuperset(entries[n].get("uses", []))}
            if more == available:
                return available
            available = more

    def install(self, names, *, pins=None, target=None):
        index = self.index()
        rows, order = {r["name"]: r for r in index["packages"]}, []
        roots = {request.split("@", 1)[0]: request for request in names}
        if pins is None:
            pins = provider_choices()
        pref = self.home / "Settings/disabled.json"
        disabled = set(json.loads(pref.read_bytes())) if pref.exists() else set()
        available = None

        def fulfill(service, preset, trail):
            nonlocal available
            if available is None:
                available = self.available_services(disabled, pins)
            explicit = pins.get(service)
            candidates = set(available)
            candidates.update((key, n) for n, r in order if n not in disabled for key in r["services"])
            if any(s == service and (explicit is None or explicit == n) for s, n in candidates):
                return
            target = explicit if explicit is not None else next(
                (n for n in roots if service in rows.get(n, {}).get("services", [])), preset.get(service))
            if target in disabled:
                raise Problem(f"PluginDisabled · {trail[-1]} → {service} → {target}")
            if not target or service not in rows.get(target, {}).get("services", []):
                raise Problem(f"MissingService · {trail[-1]} → {service} → {target or ''}")
            need(roots.get(target, target), trail)
            if not any(n == target and service in r["services"] for n, r in order):
                raise Problem(f"MissingService · {trail[-1]} → {service} → {target}")

        def need(name, trail=()):
            wanted, _, digest = name.partition("@")
            if not NAME.fullmatch(wanted):
                raise Problem(f"包名无效 {wanted}")
            if wanted in trail:
                raise Problem("依赖绕成一圈 " + wanted)
            if any(n == wanted for n, _ in order):
                return
            row = rows.get(wanted) or (_ for _ in ()).throw(Problem("仓库里没有 " + wanted))
            check_links(wanted, row)
            details = json.loads(self.verified(f"packages/{wanted}.json", row["details"]))
            match = [r for r in details["releases"] if r["digest"].startswith(digest or row["digest"])]
            if not match:
                raise Problem(f"仓库里没有 {wanted} 的这一版")
            if details["name"] != wanted:
                raise Problem(f"{wanted} 的包名与发行记录不符")
            check_release(wanted, match[0])
            if match[0]["digest"] == row["digest"] and any(
                    match[0].get(key) != row.get(key) for key in (*DECLARATIONS, "installWith", "platform")):
                raise Problem(f"{wanted} 的声明与仓库索引不符")
            # A data-only package may still depend on native code. Test each
            # selected release, including pinned dependencies and services.
            platform = match[0].get("platform")
            if not (supports(platform) if target is None else platform in (target, "any", "portable64")):
                raise Problem(f"UnsupportedPlatform · {wanted} · {match[0].get('platform')}")
            for dep in match[0]["requires"]:
                need(dep, (*trail, wanted))
            for service in match[0]["uses"]:
                fulfill(service, match[0]["installWith"], (*trail, wanted))
            order.append((wanted, match[0]))

        for name in names:
            need(name)
        todo = [(n, r) for n, r in order if not (self.place(n, r) / "package.json").exists()]
        for d in (self.parts, self.packages):
            d.mkdir(parents=True, exist_ok=True)
        size = sum(p["bytes"] + p["size"] for _, r in todo for f in r["files"] for p in f["parts"])
        if shutil.disk_usage(self.home).free < size * 1.05:
            raise Problem(f"磁盘空间不够，需要 {size / 1048576:.0f} MB")
        for name, release in todo:
            old = self.local(name, release)
            wanted = {p["object"]: p for f in release["files"] if f["sha256"] not in old for p in f["parts"]}
            with ThreadPoolExecutor(4) as pool:
                got = dict(zip(wanted, pool.map(self.part, wanted.values())))
            stage = self.parts / "incoming" / f"{name}-{release['digest'][:8]}"
            shutil.rmtree(stage, ignore_errors=True)
            for f in release["files"]:
                path = stage / f["path"]
                path.parent.mkdir(parents=True, exist_ok=True)
                if f["sha256"] in old:
                    if subprocess.run(["/bin/cp", "-c", old[f["sha256"]], path], stderr=subprocess.DEVNULL).returncode:
                        shutil.copy(old[f["sha256"]], path)
                    self.reused += f["size"]
                    continue
                whole = hashlib.sha256()
                with path.open("wb") as out:
                    for p in f["parts"]:
                        raw = got[p["object"]].read_bytes()
                        raw = lzma.decompress(raw) if p["codec"] == "xz" else raw
                        whole.update(raw), out.write(raw)
                    out.flush(), os.fsync(out.fileno())
                if path.stat().st_size != f["size"] or whole.hexdigest() != f["sha256"]:
                    raise Problem("内容核对不符 " + f["path"])
            note = dict(name=name, release=release["release"], digest=release["digest"], requires=release["requires"],
                        files=[{k: f[k] for k in ("path", "size", "sha256")} for f in release["files"]])
            verify_receipt(stage, note, release)
            write(stage / "package.json", encode(note))
            final = self.place(name, release)
            final.parent.mkdir(parents=True, exist_ok=True)
            # One rename. Before it nothing is installed, after it everything is.
            stage.rename(final)
            for part in got.values():
                part.unlink(missing_ok=True)
            self.say(f"{name} 第 {release['release']} 版")
        incoming = self.parts / "incoming"
        if incoming.exists() and not any(incoming.iterdir()):
            incoming.rmdir()
        return [n for n, _ in todo]


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    s = p.add_subparsers(dest="op", required=True)
    a = s.add_parser("check"); a.add_argument("repo", type=Path)
    a = s.add_parser("serve"); a.add_argument("repo", type=Path); a.add_argument("--port", type=int, default=8780); a.add_argument("--slow", type=float, default=0); a.add_argument("--drop", type=float, default=0)
    a = s.add_parser("get"); a.add_argument("home", type=Path); a.add_argument("names", nargs="+"); a.add_argument("--source", action="append", required=True)
    o = p.parse_args()
    try:
        if o.op == "serve":
            server = serve(o.repo, o.port, o.slow, o.drop)
            print(f"模拟源 http://127.0.0.1:{server.server_port}，按 Ctrl-C 停止", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
        elif o.op == "get":
            m = Manager(o.home, o.source, print)
            m.install(o.names)
            print(f"下载 {m.fetched / 1048576:.1f} MB，沿用本机 {m.reused / 1048576:.1f} MB")
        else:
            check(o)
    except Problem as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
