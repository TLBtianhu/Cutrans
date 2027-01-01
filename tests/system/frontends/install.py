"""Check the public service catalogue from a clean profile through installation and replacement.

Run inside a managed task with --host CUTRANS-HEADLESS --services PLUGINS --sdk SDK
[--runtime LLVM-DYLIB] [--desktop CUTRANS]. The repository is local and disposable.
"""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import select
import shutil
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from repository_fixture import publish_archives


ROOT = Path(__file__).resolve().parents[3]
ALT = "author.left"
CHILD = "author.combined"
CANVAS = "ct.ui.canvas"
GUI = "ct.gui"
FORM = "ct.ui.schema"
TYPES = "ct.timeline"
DEFAULTS = {GUI, TYPES, FORM, CANVAS}
REPLACED = {GUI, TYPES, FORM, ALT}
LEFT_CANVAS = r"""
const ct = @import("cutrans");

export fn ct_service(raw: *ct.CT, input: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const w = c.number(input, "width");
    const h = c.number(input, "height");
    const aspect = c.number(input, "aspect");
    if (!(w > 0 and h > 0 and aspect > 0)) return c.fail("画布参数无效");
    const box = c.object() orelse return null;
    if (!c.putNumber(box, "x", 0) or !c.putNumber(box, "y", 0) or
        !c.putNumber(box, "width", @min(w, h * aspect)) or
        !c.putNumber(box, "height", @min(h, w / aspect))) return null;
    return box;
}
"""


@contextmanager
def native(host, env):
    with subprocess.Popen([host, "run", "--isolated"], env=env, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, text=True) as proc:
        def call(op, **args):
            print(json.dumps(dict(op=op, args=args)), file=proc.stdin, flush=True)
            assert select.select([proc.stdout], [], [], 30)[0], op
            reply = json.loads(proc.stdout.readline())
            assert "err" not in reply, (op, reply)
            return reply
        try:
            yield call
        finally:
            proc.stdin.close()
            proc.wait(timeout=10)
        assert proc.returncode == 0


def download(call, error="", **request):
    assert call("download.start", **request)["status"] == "running"
    limit = time.monotonic() + 20
    while (status := call("download.status"))["status"] == "running":
        assert time.monotonic() < limit, status
        time.sleep(.01)
    assert status["status"] == ("failed" if error else "ready") and status["error"] == error, status
    return status


def receipts(profile):
    names = set()
    for path in (profile / "Packages").glob("*/*/package.json"):
        note = json.loads(path.read_bytes())
        assert set(note) == {"name", "release", "digest", "files", "requires"}, note
        if note["name"] == GUI:
            assert note["requires"] == [TYPES]
        names.add(note["name"])
    return names


def selected(call):
    return {r["service"]: r["name"] for r in call("service.list")["providers"] if r["selected"]}


def platform_checks(o, work, env, publisher):
    """A declaration is shared. Its exact library can still restrict installation."""
    name = "demo.scale"
    author = work / "consumer"
    author.mkdir()
    user = "author.consumer"
    (author / "plugin.json").write_text(json.dumps(dict(name=user, abi=46, title="依赖示例", requires=[name])))
    library = o.sdk / "example" / name
    tools = [sys.executable, "-B", o.sdk / "pack.py"]
    subprocess.run([*tools, author, work / f"{user}.cti", "--lib", library],
                   cwd=work, check=True, stdout=subprocess.DEVNULL)
    result = {}
    for target in sorted(publisher.PLATFORMS | {"portable64"}):
        base = work / target
        plugins = base / "plugins"
        plugins.mkdir(parents=True)
        shutil.copy(work / f"{user}.cti", plugins)
        subprocess.run([*tools, library, plugins / f"{name}.cti", "--target", target],
                       cwd=work, check=True, stdout=subprocess.DEVNULL)
        source = base / "repo"
        catalogue = SimpleNamespace(repo=source)
        publish_archives(source, plugins.glob("*.cti"))
        publisher.check(catalogue)
        index = publisher.load(source)
        rows = {r["name"]: r for r in index["packages"]}
        assert rows[user]["platform"] == "any" and rows[name]["platform"] == target
        expected = {user, name} if target in ("portable64", "aarch64-macos") else set()
        profile = base / "home"
        profile_env = dict(env, CUTRANS_HOME=str(profile), CUTRANS_SOURCE=str(source))
        with native(o.host, profile_env) as call:
            response = download(call, "" if expected else "UnsupportedPlatform", plugin=user)
            assert receipts(profile) == expected
            if not expected:
                assert name in response["message"], response
        ref = base / "reference"
        try:
            publisher.Manager(ref, [str(source)]).install([user])
        except publisher.Problem as error:
            assert not expected and name in str(error) and "UnsupportedPlatform" in str(error), error
        else:
            assert expected
        assert receipts(ref) == expected
        result[target] = dict(platform=rows[user]["platform"], installed=sorted(expected), error=response["error"])
    # A wrong platform in the index must not overrule the selected release.
    rows[name]["platform"] = "any"
    publisher.write(source / "index.json", publisher.encode(index))
    with native(o.host, dict(profile_env, CUTRANS_HOME=str(work / "mismatch"))) as call:
        download(call, "MismatchedDependencies", plugin=user)
        assert not receipts(work / "mismatch")
    try:
        publisher.Manager(work / "ref-mismatch", [str(source)]).install([user])
    except publisher.Problem as error:
        assert name in str(error) and "索引不符" in str(error)
    else:
        raise AssertionError("参考下载器未核对平台")
    return result


def run(o, work, proof):
    sys.path[:0] = [str(o.sdk), str(ROOT / "tools")]
    import client
    from plugins import factory
    from plugins import repository_cli as publisher
    repo, plugins = work / "repo", work / "services"
    plugins.mkdir()
    index = json.loads((o.services / "index.json").read_bytes())
    subset = {name: index[name] for name in [GUI, TYPES, FORM, CANVAS, "ct.mcp"]}
    for name in subset:
        shutil.copy(o.services / (name + ".cti"), plugins)
    assert subset[GUI]["installWith"] == {"canvas": CANVAS, "schema": FORM}
    assert set(subset[GUI]["uses"]) == {"canvas", "schema"} and subset[GUI]["requires"] == [TYPES]
    env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/",
               CUTRANS_SOURCE=str(repo))
    for key in ("PROVIDERS", "RUNTIME"):
        env.pop("CUTRANS_" + key, None)
    if o.runtime:
        env["CUTRANS_RUNTIME"] = str(o.runtime)
    author = work / "author"
    author.mkdir()
    (author / "plugin.zig").write_text(LEFT_CANVAS)

    def package(name, title, service, **fields):
        spec = dict(name=name, title=title, abi=46, services=[service], **fields)
        (author / "plugin.json").write_text(json.dumps(spec))
        archive = plugins / (name + ".cti")
        subprocess.run([sys.executable, "-B", o.sdk / "pack.py", author, archive, "--target", "aarch64-macos"],
                       cwd=work, check=True, stdout=subprocess.DEVNULL)
        subset[name] = factory.inspect(archive, spec, "aarch64-macos")
        return archive

    archive = package(ALT, "左上角画布", "canvas")
    package(CHILD, "组合服务", "author.bounds", uses=["canvas", "gui"])
    subset[CHILD]["installWith"] = {"canvas": ALT, "gui": GUI}
    catalog = SimpleNamespace(repo=repo)

    def publish():
        (plugins / "index.json").write_bytes(publisher.encode(subset))
        publish_archives(repo, plugins.glob("*.cti"), catalogue=subset)
        publisher.check(catalog)
        index = publisher.load(repo)
        assert index["format"] == "cutrans.repository/2"
        return next(r for r in index["packages"] if r["name"] == GUI)

    def profile(label, **extra):
        return dict(env, CUTRANS_HOME=str(work / label), **extra)

    official = publish()
    report = dict(format=publisher.FORMAT, gui=official["digest"], targets=platform_checks(o, work, env, publisher))
    empty = work / "empty"
    with native(o.host, profile("empty")) as call:
        assert selected(call) == {}
        status = download(call, plugin=GUI)
        assert status["installed"] == len(DEFAULTS) and receipts(empty) == DEFAULTS
        report["first"] = dict(bytes=status["bytes"], selections=selected(call))
        call("plugin.set", plugin=CANVAS, enabled=False)
        err = download(call, "PluginDisabled", plugin=GUI)
        assert CANVAS in err["message"] and "gui" not in selected(call)
        report["disabled"] = err["message"]
        call("install", path=str(archive))
        assert selected(call)["canvas"] == ALT
        call("uninstall", plugin=CANVAS)
        assert download(call, plugin=GUI)["installed"] == 0
    with native(o.host, profile("empty")) as call:
        assert selected(call) == {"canvas": ALT, "gui": GUI, "schema": FORM}
        assert receipts(empty) == REPLACED
        report["reopened"] = selected(call)

    with native(o.host, profile("local")) as call:
        call("install", path=str(archive))
        assert download(call, plugin=GUI)["installed"] == len(REPLACED - {ALT})
        assert receipts(work / "local") == REPLACED
    # The outer selection is also available when installing a nested consumer.
    with native(o.host, profile("nested")) as call:
        assert download(call, plugin=CHILD)["installed"] == len(REPLACED | {CHILD})
        assert receipts(work / "nested") == REPLACED | {CHILD}
        report["nested"] = selected(call)
        assert report["nested"]["author.bounds"] == CHILD
        call("plugin.set", plugin=ALT, enabled=False)
        assert "author.bounds" not in selected(call)
        call("plugin.set", plugin=ALT, enabled=True)
        assert report["nested"] == selected(call)
    with native(o.host, profile("chosen", CUTRANS_PROVIDERS=json.dumps({"canvas": ALT}))) as call:
        download(call, plugin=GUI)
        assert receipts(work / "chosen") == REPLACED
    with native(o.host, profile("bad-choice", CUTRANS_PROVIDERS='{"canvas":2}')) as call:
        download(call, "InvalidProviders", plugin=GUI)
        assert not receipts(work / "bad-choice")
    with native(o.host, profile("missing", CUTRANS_PROVIDERS=json.dumps({"canvas": "unknown.canvas"}))) as call:
        failure = download(call, "MissingService", plugin=GUI)
        assert not receipts(work / "missing") and "unknown.canvas" in failure["message"]
        report["missing"] = failure["message"]

    with native(o.host, profile("sdk")) as call:
        call("install", path=str(archive))
    client.install_services(o.host, work / "sdk", o.services, env=env, services=["gui", "mcp"])
    assert receipts(work / "sdk") == REPLACED | {"ct.mcp"}
    connection = client.Client(o.host, mode="isolated")
    connection.env = profile("sdk")
    with connection as c:
        assert download(c.call, plugin=GUI)["installed"] == 0
        report["mcp"] = selected(c.call)
        box = c.call("service.call", service="canvas", input=dict(width=720, height=480, aspect=1))["value"]
        assert box == dict(x=0, y=0, width=480, height=480), box

    if o.desktop:
        def gui_install(label):
            shot = proof / f"{label}.png"
            controls = work / f"{label}.json"
            script = ("id:studio/plugins;id:library/available;live:0.6;id:repository/search;type:ct.gui;"
                      f"targets:{controls};id:download/ct.gui;live:1")
            done = subprocess.run([o.desktop, "--silent", "--nanoui-dark", f"--nanoui-snapshot={shot}",
                                   f"--nanoui-script={script}"], cwd=work, env=profile("desktop"),
                                  text=True, capture_output=True, timeout=60)
            assert done.returncode == 0, done.stderr[-1600:]
            button = next(row for row in json.loads(controls.read_bytes()) if row["id"] == "download/ct.gui")
            assert button["action"] == "install", button
            return button["label"]

        with native(o.host, profile("desktop")) as call:
            call("install", path=str(archive))
        assert gui_install("install38") == "下载安装"
        assert receipts(work / "desktop") == REPLACED
        report["desktop"] = sorted(receipts(work / "desktop"))
        with native(o.host, profile("desktop")) as call:
            call("uninstall", plugin=ALT)
        assert gui_install("repair38") == "补齐服务"
        assert receipts(work / "desktop") == DEFAULTS
        report["repair"] = sorted(receipts(work / "desktop"))

    subset[GUI]["installWith"]["canvas"] = ALT
    changed = publish()
    assert changed["digest"] == official["digest"] and changed["release"] == official["release"]
    assert changed["details"] != official["details"]
    with native(o.host, profile("new")) as call:
        download(call, plugin=GUI)
        assert receipts(work / "new") == REPLACED
        report["newPreset"] = selected(call)
    downloader = publisher.Manager(work / "ref", [str(repo)])
    assert set(downloader.install([GUI])) == REPLACED and not downloader.install([GUI])
    folder = next((work / "ref/Packages" / GUI).iterdir())
    note = json.loads((folder / "package.json").read_bytes())
    with native(o.host, profile("bad-receipt")) as call:
        publisher.write(folder / "package.json", publisher.encode(dict(note, installWith={"canvas": CANVAS})))
        download(call, "InvalidReceipt", path=str(folder))
        publisher.write(folder / "package.json", publisher.encode(dict(note, requires=[ALT])))
        download(call, "MismatchedDependencies", path=str(folder))
        assert not receipts(work / "bad-receipt")
        publisher.write(folder / "package.json", publisher.encode(note))
        assert download(call, path=str(folder))["installed"] == 1
        assert receipts(work / "bad-receipt") == {GUI}
        report["literalImport"] = sorted(receipts(work / "bad-receipt"))
    del subset[GUI]["installWith"]["canvas"]
    publish()
    with native(o.host, profile("no-preset")) as call:
        assert "canvas" in download(call, "MissingService", plugin=GUI)["message"]
        assert receipts(work / "no-preset") == set()
    bad = publisher.load(repo)
    # Even a self-consistent index and details file cannot change the services
    # declared by a CTI. The staging area must publish nothing on a mismatch.
    forged = next(r for r in bad["packages"] if r["name"] == GUI)
    details_file = repo / "packages" / (GUI + ".json")
    details = json.loads(details_file.read_bytes())
    details["releases"][0]["services"] = forged["services"] = ["other.gui"]
    publisher.write(details_file, publisher.encode(details))
    forged["details"] = publisher.sha(details_file.read_bytes())
    publisher.write(repo / "index.json", publisher.encode(bad))
    with native(o.host, profile("forged")) as call:
        call("install", path=str(archive))
        download(call, "MismatchedDependencies", plugin=GUI)
        assert receipts(work / "forged") == {ALT}
    next(r for r in bad["packages"] if r["name"] == GUI)["uses"] = []
    publisher.write(repo / "index.json", publisher.encode(bad))
    with native(o.host, profile("invalid")) as call:
        download(call, "InvalidRepository", plugin=GUI)
        assert not receipts(work / "invalid")
    (proof / "install38.json").write_bytes(publisher.encode(report))
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("host", "sdk", "services", "desktop", "runtime"):
        parser.add_argument("--" + field, type=lambda p: Path(p).resolve(), required=field in ("host", "sdk", "services"))
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as temp:
        run(parser.parse_args(), Path(temp), Path(os.environ["CUTRANS_PROOF_DIR"]))
