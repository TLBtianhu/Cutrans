"""An environment is a folder that people may read, edit, copy and lose power on."""
import json
import os
from pathlib import Path
import random
import shutil
import signal
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services
import disk

SDK = Path(__file__).resolve().parents[3] / "sdk"
sys.path.insert(0, str(SDK))
from client import Client, ToolError


def check(exe, runtime, tmp):
    home, archives = tmp / "home", []
    for source in (SDK / "example/demo.scale", SDK / "example/demo.dial", Path(__file__).resolve().parents[1] / "fixtures/demo.readout"):
        path = tmp / (source.name + ".cti")
        subprocess.run([sys.executable, "-B", SDK / "pack.py", source, path], check=True, cwd=tmp, stdout=subprocess.DEVNULL)
        archives.append(path)

    prepare_services(exe, home, runtime=runtime)
    def client():
        c = Client(exe, home=home, mode="isolated")
        c.env.update(CUTRANS_RUNTIME=str(runtime), HOME=str(tmp), TMPDIR=str(tmp) + "/")
        return c

    def refused(c, op, *words, **args):
        try:
            c.call(op, **args)
        except ToolError as error:
            assert all(w in str(error) for w in words), error
        else:
            raise AssertionError((op, words))

    def edit(path, change):
        d = json.loads(path.read_bytes())
        change(d)
        path.write_text(json.dumps(d, ensure_ascii=False))

    root = home / "Environments"
    mine = root / "手改"
    with client() as c:
        for path in archives:
            c.call("install", path=str(path))
        c.call("env.create", environment="手改")
        s = c.call("open", environment="手改")["space"]
        one = c.call("create", space=s, plugin="demo.dial", title="一")["id"]
        two = c.call("create", space=s, plugin="demo.dial", title="二")["id"]
        c.call("close", space=s)
    assert set(disk.files(mine)) == {"environment.json", "next", "Compositions/1.cut", "Compositions/2.cut"}
    original = disk.files(mine)
    first = json.loads(original["environment.json"])

    # 1 Text changed by hand, including one that brings in another plugin.
    edit(mine / "Compositions/2.cut", lambda d: d.update(plugin="demo.readout", title="我改的", values=dict(source=one)))
    with client() as c:
        s = c.call("open", environment="手改")["space"]
        state = c.call("state", space=s)
        assert state["comps"]["2"]["title"] == "我改的" and state["revision"] == first["revision"] + 1
        assert set(state["packages"]) == {"demo.scale", "demo.dial", "demo.readout"} and not state["canUndo"]
        c.call("env.flush", space=s)
        assert disk.read(mine)["packages"] == state["packages"]
    # 2 What the plugins refuse stays as it is, and the message names it.
    for text, words in (("{", ("InvalidComposition", "Compositions/2.cut")),
                        (json.dumps(dict(plugin="demo.dial", title="坏", values=dict(nonsense=1))), ("open",)),
                        (json.dumps(dict(plugin="demo.readout", title="坏", values=dict(source=99))), ("MissingComposition",))):
        kept = (mine / "Compositions/2.cut").read_bytes()
        (mine / "Compositions/2.cut").write_text(text)
        before = disk.files(mine)
        with client() as c:
            refused(c, "open", *words, environment="手改")
        assert disk.files(mine) == before
        (mine / "Compositions/2.cut").write_bytes(kept)
    # 3 Extra files belong to someone else.
    (mine / "说明.txt").write_text("别动")
    # 4 A copy made outside keeps numbers and content, but not the identity.
    shutil.copytree(mine, root / "拷贝")
    outside = tmp / "带走"
    with client() as c:
        s = c.call("open", environment="拷贝")["space"]
        assert c.call("state", space=s)["comps"] == disk.read(mine)["comps"]
        assert c.call("env.status", space=s)["id"] != first["id"]
        c.call("env.export", environment="手改", path=str(outside))
        c.call("env.import", environment="又回来", path=str(outside))
        c.call("env.save", space=s, environment="另存")
    ids = {name: json.loads((root / name / "environment.json").read_bytes())["id"] for name in ("手改", "拷贝", "又回来", "另存")}
    assert ids["手改"] == first["id"] == json.loads((outside / "environment.json").read_bytes())["id"]
    assert len(set(ids.values())) == 4, ids
    assert (mine / "说明.txt").read_text() == "别动"
    shutil.rmtree(root / "手改"), shutil.rmtree(root / "又回来")
    with client() as c:
        c.call("env.import", environment="回家", path=str(outside))
    assert json.loads((root / "回家/environment.json").read_bytes())["id"] == first["id"]

    # 5 Kill the process while it saves. Both texts always tell the same story.
    with client() as c:
        c.call("env.create", environment="断电")
        s = c.call("open", environment="断电")["space"]
        for title in "甲乙":
            c.call("create", space=s, plugin="demo.dial", title=title)
    rounds, seen, leftovers = 40, set(), 0
    chance = random.Random(77)
    for turn in range(rounds):
        with client() as c:
            s = c.call("open", environment="断电")["space"]
            state = c.call("state", space=s)
            values = [state["comps"][n]["values"]["amount"] for n in "12"]
            assert values[0] == values[1], (turn, values)
            end = time.perf_counter() + chance.uniform(0, .03)
            n = 0
            while time.perf_counter() < end:
                n += 1
                value = (turn * 1000 + n) / 1e6
                c.call("batch", space=s, edits=[dict(id=i, patches=[dict(op="replace", path="/amount", value=value)]) for i in (1, 2)])
            c.process.send_signal(signal.SIGKILL)
            c.process.wait(timeout=10)
        leftovers += (root / "断电/.save").exists()
        seen.add(values[0])
    assert len(seen) > rounds // 2, "没有真正改到"
    with client() as c:
        s = c.call("open", environment="断电")["space"]
        c.call("close", space=s)
    assert set(disk.files(root / "断电")) == {"environment.json", "next", "Compositions/1.cut", "Compositions/2.cut"}
    print(f"环境文件夹通过。强杀 {rounds} 次，其中 {leftovers} 次正在存盘，{len(seen)} 个不同的结果，没有一次半新半旧")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as folder:
        check(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), Path(folder).resolve())
