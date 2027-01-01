"""Several versions of one plugin live side by side, and each environment keeps to its own."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services
import disk

ROOT = Path(__file__).resolve().parents[3]
SDK = ROOT / "sdk"
sys.path[:0] = [str(SDK), str(ROOT / "tools")]
from client import Client, ToolError
from plugins import profile_root

SOURCE = r"""
#include "Cutrans.h"
#include <stdio.h>
CTV ct_render(CT *c, CTV v) {
    CTV out = c->object(c);
    c->put(c,out,"value",c->num(c,c->number(c->get(v,"n"))*FACTOR));
    return out;
}
"""
READER = r"""
#include "Cutrans.h"
#include <stdio.h>
static CTV text(CT *c, const char *package, const char *name) {
    const char *path = c->file(c, package, name);
    if (!path) return c->str(c, "absent");
    FILE *f = fopen(path, "rb");
    if (!f) return c->str(c, "unreadable");
    char buf[64]; size_t n = fread(buf, 1, 63, f); buf[n] = 0; fclose(f);
    return c->str(c, buf);
}
CTV ct_render(CT *c, CTV v) {
    CTV out = c->object(c);
    const char *other = c->text(c->get(v, "package"));
    c->put(c,out,"own",text(c,NULL,"words/a.txt"));
    c->put(c,out,"folder",text(c,NULL,"words"));
    c->put(c,out,"outside",text(c,NULL,"../package.json"));
    c->put(c,out,"other",text(c,other,"model.bin"));
    return out;
}
"""


def main(exe, runtime, tmp):
    os.environ.update(CUTRANS_RUNTIME=str(runtime), HOME=str(tmp), TMPDIR=str(tmp) + "/")

    def pack(label, source, name, title, *flags, **more):
        folder = tmp / label
        folder.mkdir()
        manifest = dict(abi=49, name=name, title=title, formats={name + ".v": dict(present="value")}, projection=name + ".v",
                        schema=dict(type="object", fields=dict(n=dict(type="number", default=1)))) | more
        (folder / "plugin.json").write_text(json.dumps(manifest))
        (folder / "plugin.c").write_text(source)
        # The packer takes no compiler flags, so the variants differ in text.
        subprocess.run([sys.executable, "-B", SDK / "pack.py", folder, tmp / (label + ".cti")], check=True, cwd=tmp, stdout=subprocess.DEVNULL)
        return str(tmp / (label + ".cti"))

    one, two, three = (pack(f"v{k}", SOURCE.replace("FACTOR", str(10 ** k)), "test.times", f"第 {k} 种") for k in (1, 2, 3))

    def client(home="home"):
        prepare_services(exe, tmp / home, runtime=runtime, services="mcp")
        return Client(exe, home=tmp / home, mode="isolated")

    def refused(c, op, *words, **args):
        try:
            c.call(op, **args)
        except ToolError as error:
            assert all(w in str(error) for w in words), error
        else:
            raise AssertionError((op, words))

    def value(c, space, n=1):
        return c.call("observe", space=space, id=n)["value"]["value"]

    def title(c, **args):
        return next(p["title"] for p in c.call("plugins", **args)["plugins"] if p["name"] == "test.times")

    home = tmp / "home"
    with client() as c:
        c.call("install", path=one)
        assert c.call("install", path=one) == c.call("install", path=one)
        c.call("env.create", environment="甲")
        a = c.call("open", environment="甲")["space"]
        assert c.call("create", space=a, plugin="test.times", values=dict(n=3))["id"] == 1 and value(c, a) == 30
        idle = c.call("blank")["space"]
        undone = c.call("blank")["space"]
        c.call("create", space=undone, plugin="test.times", values=dict(n=1))
        c.call("undo", space=undone)
        # 1 A new version does not touch those who work with the old one.
        c.call("install", path=two)
        assert value(c, a) == 30 and title(c, space=a) == "第 1 种" and title(c) == "第 2 种"
        c.call("patch", space=a, id=1, patches=[dict(op="replace", path="/n", value=4)])
        assert value(c, a) == 40
        assert title(c, space=idle) == "第 2 种" and title(c, space=undone) == "第 1 种"
        c.call("redo", space=undone)
        assert value(c, undone) == 10
        c.call("env.create", environment="乙")
        b = c.call("open", environment="乙")["space"]
        c.call("create", space=b, plugin="test.times", values=dict(n=3))
        assert value(c, b) == 300 and value(c, a) == 40
        rows = [row for row in c.call("library")["packages"] if row["name"] == "test.times"]
        assert [(r["release"], r["newest"]) for r in rows] == [(2, True), (1, False)]
        c.call("env.flush", space=a), c.call("env.flush", space=b)
        rows = [row for row in c.call("library")["packages"] if row["name"] == "test.times"]
        assert [r["environments"] for r in rows] == [["乙"], ["甲"]]
        newer, older = (r["digest"] for r in rows)
        # 2 Logic moves only between equal versions, or into a space that has none yet.
        copy = {"from": a, "roots": [1]}
        before = c.call("state", space=b)
        refused(c, "env.copy", "PackageVersionDiffers", "test.times", **copy, space=b)
        assert c.call("state", space=b) == before and value(c, b) == 300
        new = c.call("env.copy", **copy, space=idle)["ids"][0]
        assert value(c, idle, new) == 40 and title(c, space=idle) == "第 1 种"
        # 3 Nobody loses a version by accident.
        refused(c, "uninstall", "PackageInUse", plugin="test.times", digest=older[:8])
        for s in (a, b, idle, undone):
            c.call("close", space=s)
        refused(c, "uninstall", "PackageInEnvironments", "甲", plugin="test.times", digest=older[:8])
        refused(c, "uninstall", "PackageInEnvironments", "甲", "乙", plugin="test.times")
        refused(c, "uninstall", "MissingPackage", plugin="test.times", digest="0" * 64)
    assert [n["release"] for n in disk.packages(home)["test.times"]] == [2, 1]

    kept = disk.files(home / "Environments/甲")
    with client() as c:
        a, b = (c.call("open", environment=n)["space"] for n in "甲乙")
        assert (value(c, a), value(c, b)) == (40, 300)
        c.call("close", space=a)
        c.call("uninstall", plugin="test.times", digest=older, force=True)
        refused(c, "open", "PackageDigestMismatch", "test.times@" + older[:8], environment="甲")
        assert value(c, b) == 300
        # The content comes back, and with it the environment. Nobody wrote to it.
        c.call("install", path=one)
        a = c.call("open", environment="甲")["space"]
        assert value(c, a) == 40 and title(c, space=a) == "第 1 种"
        c.call("close", space=a)
    assert disk.files(home / "Environments/甲") == kept

    # 4 One bad folder costs one version, not the start.
    c3 = tmp / "v3.cti"
    profile_root.plugin(home, c3)
    damaged = next(p for p in home.glob("Packages/test.times/*/test.times.cti") if disk.hashlib.sha256(p.read_bytes()).hexdigest() == disk.hashlib.sha256(c3.read_bytes()).hexdigest())
    damaged.write_bytes(damaged.read_bytes()[:-9])
    with client() as c:
        listing = c.call("library")
        assert [b["err"] for b in listing["broken"]] == ["DigestMismatch"] and listing["broken"][0]["path"].startswith("Packages/test.times/")
        assert value(c, c.call("open", environment="甲")["space"]) == 40
        # What was installed last leads, also when it is an old acquaintance.
        assert title(c) == "第 1 种"
        c.call("install", path=str(c3))
        assert title(c) == "第 3 种" and c.call("library")["broken"] == []

    # 4b Two packages that change together, in either order. The names of a public list are renamed in both.
    row = dict(type="array", identity=True, items=dict(type="object", fields=dict(n=dict(type="number"))))
    maker = '#include "Cutrans.h"\nCTV ct_render(CT *c, CTV v) { return c->object(c); }\n'
    pairs = {}
    for word in ("rows", "items"):
        folder = tmp / ("base-" + word)
        folder.mkdir()
        (folder / "plugin.json").write_text(json.dumps(dict(abi=49, name="pair.base", title=word, formats={"pair.list": dict(present="value", collections={word: dict(title="行")})})))
        subprocess.run([sys.executable, "-B", SDK / "pack.py", folder, tmp / f"base-{word}.cti"], check=True, cwd=tmp, stdout=subprocess.DEVNULL)
        user = tmp / ("user-" + word)
        user.mkdir()
        (user / "plugin.json").write_text(json.dumps(dict(abi=49, name="pair.user", title=word, requires=["pair.base"], projection="pair.list",
                                                         publish={word: dict(path="/list")}, schema=dict(type="object", fields=dict(list=row)))))
        (user / "plugin.c").write_text(maker)
        subprocess.run([sys.executable, "-B", SDK / "pack.py", user, tmp / f"user-{word}.cti", "--lib", folder], check=True, cwd=tmp, stdout=subprocess.DEVNULL)
        pairs[word] = [str(tmp / f"{k}-{word}.cti") for k in ("base", "user")]
    for turn, order in enumerate((1, -1)):
        with client(f"pair{turn}") as c:
            for path in pairs["rows"]:
                c.call("install", path=path)
            c.call("env.create", environment="老")
            old = c.call("open", environment="老")["space"]
            c.call("create", space=old, plugin="pair.user")
            first, second = pairs["items"][::order]
            c.call("install", path=first)
            fresh = c.call("blank")["space"]
            refused(c, "create", "pair.user", space=fresh, plugin="pair.user")
            assert {p["name"] for p in c.call("plugins")["plugins"]} == {"ct.mcp", "pair.base", "pair.user"}
            c.call("install", path=second)
            c.call("create", space=fresh, plugin="pair.user")
            c.call("observe", space=old, id=1), c.call("catalog", space=old, id=1, collection="rows"), c.call("catalog", space=fresh, id=1, collection="items")

    # 5 Attached files and data packages. A plugin sees its own and the declared ones.
    fields = dict(schema=dict(type="object", fields=dict(package=dict(type="string", default="test.model"))), data=["test.model"])
    pack("reader", READER, "test.reader", "读文件", **fields)
    words = tmp / "words-source/words"
    words.mkdir(parents=True)
    (words / "a.txt").write_text("自己的")
    model = tmp / "model-source"
    model.mkdir()
    (model / "model.bin").write_text("模型")
    shelf = tmp / "shelf"
    profile_root.new(shelf)
    profile_root.local(shelf, "test.model", "模型包", model)
    # The packer lays such a package out as a folder with a receipt.
    place = tmp / "reader-package"
    subprocess.run([sys.executable, "-B", SDK / "pack.py", tmp / "reader", place, "--files", words.parent], check=True, cwd=tmp, stdout=subprocess.DEVNULL)
    with client() as c:
        spoiled = tmp / "spoiled"
        shutil.copytree(place, spoiled)
        (spoiled / "files/words/a.txt").write_text("别人的")
        refused(c, "install", "PackageFileChanged", "files/words/a.txt", path=str(spoiled))
        assert not (home / "Packages/test.reader").exists()
        c.call("install", path=str(place))
        c.call("env.create", environment="丙")
        s = c.call("open", environment="丙")["space"]
        item = c.call("create", space=s, plugin="test.reader")["id"]
        seen = lambda: c.call("observe", space=s, id=item)["value"]
        assert seen() == dict(own="自己的", folder="", outside="absent", other="absent")
        c.call("install", path=str(next(shelf.glob("Packages/test.model/*"))))
        assert seen()["other"] == "模型"
        assert "test.model" not in c.call("state", space=s)["packages"]
        c.call("patch", space=s, id=item, patches=[dict(op="replace", path="/package", value="test.times")])
        refused(c, "observe", "UndeclaredDependency", space=s, id=item)
        c.call("undo", space=s)
        c.call("env.export", space=s, path=str(tmp / "交接"), includePackages=True)
    # 6 A handover is a small big folder. Its files arrive intact elsewhere.
    assert set(disk.packages(tmp / "交接")) == {"test.reader"}
    print(profile_root.check(tmp / "交接"))
    with client("elsewhere") as c:
        c.call("env.import", path=str(tmp / "交接"), environment="丙")
        s = c.call("open", environment="丙")["space"]
        assert c.call("observe", space=s, id=item)["value"] == dict(own="自己的", folder="", outside="absent", other="absent")
        assert disk.packages(tmp / "elsewhere") == dict(disk.packages(tmp / "交接"), **{"ct.mcp": disk.packages(home)["ct.mcp"]})
    print("插件多版并存通过：各环境各用各的，新装不动旧的，坏包只影响自己，附带文件随包走")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as folder:
        main(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), Path(folder).resolve())
