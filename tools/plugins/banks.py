#!/usr/bin/env python3
"""用本机 0.46 SDK 和运行程序从官方 UTAU 素材制作私人资源包。

在托管任务中运行 python3 -B tools/plugins/banks.py "out/releases/Cutrans 0.46 · 构建 109" --fetch
已有两个官方 ZIP 时可指定 --source 目录。只有传 --install 数据根目录时才安装。
不要将源素材、生成的声库或带有它们的交付目录加入出厂插件仓库。
"""
import argparse
import base64
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import zipfile

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from plugins.repository_cli import ABI, read_archive

PRIVATE = Path(__file__).resolve().parents[2] / ".local/private-banks"
VOICE = "ct.singing.voice"
FIELD = "ct.singing.bank"
# Isolated sustained phoneme. Check the named resource against its asset import.
PROBE = dict(bpm=120, notes=[dict(beat=0.25, duration=1.5, pitch=63, lyric="な")])
RATE = 48000


@dataclass(frozen=True)
class Source:
    name: str
    title: str
    edition: str
    filename: str
    sha: str
    site: str
    terms: str
    avatar: str
    terms_file: str
    folders: tuple

    @property
    def key(self):
        return self.name + "/main"


REI = Source("local.adachi-rei", "足立レイ", "UTAU 3.5.0", "adachi-rei-3.5.0.zip",
             "b96d1b21145f22e573afd9ec8aeaad0ec9cbaee581c2623c64addeb31de46b3d",
             "https://mechanicalgirl.jp/adachi-rei/", "https://mechanicalgirl.jp/guidelines/",
             "Rei.bmp", "利用規約等/足立レイのガイドライン.txt", ("",))
TETO = Source("local.kasane-teto", "重音テト", "通常音源 单独音＋连续音", "TETO-tougou-110401.zip",
              "81f84bb0095d2e4b5cf51672e2fc6d461919d19d2cfd883879fdc150c783d142",
              "https://kasaneteto.jp/utau/", "https://kasaneteto.jp/guideline/voice.html",
              "teto.bmp", "使用許諾条件.txt", ("重音テトエクストラ/", "重音テト単独音/", "重音テト連続音/"))
SOURCES = (REI, TETO)


def sha(path):
    digest = hashlib.sha256()
    with path.open("rb") as src:
        for block in iter(lambda: src.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf8")


def fetch(source, dest):
    """Get the official downloadable library, stop if it is no longer this edition."""
    curl = ["curl", "--proto", "=https", "--proto-redir", "=https",
            "--max-time", "180", "--retry", "2", "-fsSL"]
    if source == REI:
        html = subprocess.check_output(curl + [source.site]).decode()
        link = re.search(r'href="(https://www\.dropbox\.com/[^"]*?/ver3\.5\.0\.zip\?[^"]+)".*?>足立レイ ver3\.5\.0<', html)
        if not link:
            raise ValueError(f"请到 {source.site} 核对足立レイ 3.5.0 的下载入口")
        url = link[1].replace("&amp;", "&").replace("dl=0", "dl=1")
    else:
        url = "https://kasaneteto.jp/assets/download/utau/" + source.filename
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        part = Path(tmp) / source.filename
        subprocess.run(curl + [url, "-o", part], check=True)
        if sha(part) != source.sha:
            raise ValueError(f"{source.title} 官方下载与核对过的版本不符，请核对版本和使用条款")
        part.rename(dest)


def zip_name(entry):
    if entry.flag_bits & 0x800:
        return entry.filename
    return entry.filename.encode("cp437").decode("cp932")


def prepare(source, archive, work):
    """Only pass the real oto.ini tables, their recordings and pitch marks to the importer."""
    if sha(archive) != source.sha:
        raise ValueError(f"{archive} 与已核对的官方 ZIP 不一致")
    payload = work / "payload"
    payload.mkdir(parents=True)
    selected = work / "samples.zip"
    with zipfile.ZipFile(archive) as src, zipfile.ZipFile(selected, "w") as out:
        entries = {zip_name(item): item for item in src.infolist()}
        root, = [p[:-len("character.txt")] for p in entries if p.endswith("/character.txt")]
        def read(path):
            return src.read(entries[root + path])
        for folder in source.folders:
            raw = read(folder + "oto.ini")
            text = raw.decode("cp932")
            out.writestr(folder + "oto.ini", text.encode("utf8"))
            names = {row.partition("=")[0].strip() for row in text.splitlines() if "=" in row}
            for wav in sorted(names):
                if not wav.lower().endswith(".wav") or "/" in wav or "\\" in wav:
                    raise ValueError(f"非采样条目 {wav!r}")
                out.writestr(folder + wav, read(folder + wav))
                frq = folder + wav[:-4] + "_wav.frq"
                if root + frq in entries:
                    out.writestr(frq, read(frq))
        (payload / "readme.txt").write_bytes(read("readme.txt"))
        (payload / "terms.txt").write_bytes(read(source.terms_file))
        # Keep the supplied character icon exactly at its original dimensions.
        icon = work / source.avatar
        icon.write_bytes(read(source.avatar))
        subprocess.run(["/usr/bin/sips", "-s", "format", "png", icon, "--out", payload / "avatar.png"],
                       check=True, stdout=subprocess.DEVNULL)
    save(payload / "source.json", dict(title=source.title, edition=source.edition, source=source.site,
                                      terms=source.terms, sha256=source.sha, use="个人本机使用，请勿分发"))
    return selected


def install_engine(c, plugins):
    installed = set()
    def visit(name):
        if name in installed:
            return
        path = plugins / (name + ".cti")
        manifest, _ = read_archive(path)
        if manifest["name"] != name:
            raise ValueError(f"{path} 的名称与清单不符")
        for dependency in manifest.get("requires", []):
            visit(dependency)
        c.call("install", path=str(path))
        installed.add(name)
    visit("ct.singing")


def observe(c, space, song, first=0, frames=RATE, rate=RATE):
    result = c.call("observe", space=space, id=song,
                    request=dict(t=first / rate, frames=frames, rate=rate))
    return base64.b64decode(result["audio"], validate=True)


def preview(release, work, payload):
    """Render the imported bank as an asset before exposing it as a resource."""
    from client import install_services

    home = work / "preview"
    host, env = runtime(release, work, home)
    install_services(host, home, release / "Plugins", env=env, services=["mcp", "encode.wav"])
    with cli(release, work, home) as c:
        install_engine(c, release / "Plugins")
        space = c.call("blank")["space"]
        item = c.call("asset.import", space=space, path=str(payload / "声库.ctdata"))["id"]
        song = c.call("create", space=space, plugin="ct.singing", values=dict(PROBE, bank=item))["id"]
        wav = observe(c, space, song)
        if not any(wav[wav.index(b"data") + 8:]):
            raise ValueError(f"声库试音为空 {payload}")
        (payload / "试听.wav").write_bytes(wav)


def convert(c, selected, work):
    """Use the same importer and storage transaction as the author."""
    space = c.call("blank")["space"]
    song = c.call("create", space=space, plugin="ct.singing", values=PROBE)["id"]
    file = c.call("asset.import", space=space, path=str(selected))["id"]
    job = c.call("job.start", space=space, id=song, name="importBank", args=dict(file=file))["job"]
    started = time.monotonic()
    while True:
        state = c.call("job.status", space=space, job=job)
        if state["status"] not in ("queued", "running"):
            break
        if time.monotonic() - started > 300:
            c.call("job.cancel", space=space, job=job)
            raise TimeoutError("导入声库超过五分钟")
        time.sleep(.05)
    if state["status"] != "ready":
        raise RuntimeError(state)
    c.call("job.commit", space=space, job=job)
    bank = c.call("read", space=space, id=song)["value"]["bank"]
    target = work / "payload/声库.ctdata"
    c.call("asset.export", space=space, id=bank, path=str(target))
    wav = observe(c, space, song)
    if not any(wav[wav.index(b"data") + 8:]):
        raise ValueError("声库导入后试音为空")
    (work / "payload/试听.wav").write_bytes(wav)
    with target.open("rb") as f:
        magic, size, count, _, samples, marks, _ = struct.unpack("<8s6I", f.read(32))
    if magic != b"CTVBNK01" or size != target.stat().st_size or not samples or not count:
        raise ValueError(f"{target} 无效")
    return dict(zipSha256=None, bankBytes=size, pronunciations=count, recordings=samples, marks=marks,
                bankSha256=sha(target), probeSha256=hashlib.sha256(wav).hexdigest(), status=state.get("message"))


def build(source, release, work, library):
    package = work / "package"
    manifest = dict(abi=ABI, name=source.name, title=source.title, icon="voice", requires=[VOICE],
                    exports=dict(main=dict(format=FIELD, title=source.title, description=source.edition,
                                           path="声库.ctdata", avatar="avatar.png", preview="试听.wav")))
    save(work / "plugin.json", manifest)
    dep = work / "voice"
    dep.mkdir()
    target, archive = read_archive(release / f"Plugins/{VOICE}.cti")
    if target["name"] != VOICE:
        raise ValueError(f"声库目标应为 {VOICE}，实际为 {target['name']}")
    (dep / "plugin.json").write_text(archive["manifest"], encoding="utf8")
    subprocess.run([sys.executable, "-B", release / "SDK/pack.py", work, package,
                    "--files", work / "payload", "--lib", dep], check=True, cwd=work)
    receipt = json.loads((package / "package.json").read_bytes())
    parent = library / source.name
    parent.mkdir(parents=True, exist_ok=True)
    dest = parent / ("1-" + receipt["digest"][:8])
    if dest.exists():
        if (dest / "package.json").read_bytes() != (package / "package.json").read_bytes():
            raise ValueError(f"现有声库收据不一致 {dest}")
        for file in receipt["files"]:
            if sha(dest / file["path"]) != file["sha256"]:
                raise ValueError(f"现有声库内容不一致 {dest}")
    else:
        shutil.move(package, dest)
    return dest


def runtime(release, work, home):
    host = release / "Cutrans 0.46.app/Contents/MacOS/cutrans-headless"
    env = dict(os.environ, CUTRANS_HOME=str(home.resolve()), HOME=str(work),
               CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/")
    env.pop("CUTRANS_RUNTIME", None)
    return host, env


def cli(release, work, home):
    from client import Client
    host, env = runtime(release, work, home)
    c = Client(host, home=home, mode="isolated")
    c.env = env
    return c


def install_banks(release, work, home, report):
    """Install private resources through the bare runtime, without requiring MCP."""
    host, env = runtime(release, work, home)
    for name, row in report.items():
        path = Path(row["package"])
        manifest, _ = read_archive(path / (name + ".cti"))
        command = dict(op="install", args=dict(path=str(path)))
        reply = subprocess.run([host, "run", "--isolated"], env=env,
                               input=json.dumps(command) + "\n", text=True, stdout=subprocess.PIPE,
                               check=True, timeout=120)
        receipt = json.loads(reply.stdout)
        if receipt != manifest:
            raise ValueError(f"{name} 安装回执不符，请确认已安装 {VOICE} · {reply.stdout[:300]}")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("release", type=Path, help="含 0.46 应用、SDK 和 Plugins 的发行目录")
    p.add_argument("--source", type=Path, default=Path(os.environ["CUTRANS_SCRATCH_DIR"]))
    p.add_argument("--fetch", action="store_true", help="从官网补齐缺失 ZIP，保存到当前任务临时目录")
    p.add_argument("--install", type=Path, help="将两个本机包安装到指定的现有 Cutrans 数据目录")
    args = p.parse_args()
    release = args.release.resolve()
    sys.path.insert(0, str(release / "SDK"))
    from client import install_services
    scratch = Path(os.environ["CUTRANS_SCRATCH_DIR"])
    report = {}
    with tempfile.TemporaryDirectory(dir=scratch) as temp:
        base = Path(temp)
        for source in SOURCES:
            original = args.source.resolve() / source.filename
            if not original.exists() and args.fetch:
                original = scratch / source.filename
                if not original.exists():
                    fetch(source, original)
            work = base / source.name
            selected = prepare(source, original, work)
            temp_client = cli(release, work, work / "home")
            install_services(temp_client.command[0], work / "home", release / "Plugins",
                             env=temp_client.env, services=["mcp", "encode.wav"])
            with temp_client as c:
                install_engine(c, release / "Plugins")
                data = convert(c, selected, work)
            dest = build(source, release, work, PRIVATE)
            data.update(zipSha256=source.sha, site=source.site, terms=source.terms, package=str(dest),
                        digest=json.loads((dest / "package.json").read_bytes())["digest"])
            report[source.name] = data
        if args.install:
            home = args.install.resolve(strict=True)
            if not (home / "root.json").is_file():
                raise ValueError(f"缺少数据目录标记 {home}")
            install_banks(release, base, home, report)
    save(Path(os.environ["CUTRANS_PROOF_DIR"]) / "banks33-packages.json", report)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
