"""Run with a frozen release folder inside a managed task."""
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
release = Path(sys.argv[1]).resolve()
sdk = release / 'SDK'
programs = release / 'Cutrans 0.49.app/Contents/MacOS'
host = programs / 'cutrans-headless'
proof = Path(os.environ['CUTRANS_PROOF_DIR'])
sys.path.insert(0, str(sdk))
from client import Client, ToolError, install_services

name = "共用原画"


def build(tmp):
    for path in sorted(HERE.glob("guest.*")):
        subprocess.run([sys.executable, "-B", sdk/"pack.py", path, tmp/(path.name+".cti"),
                        "--lib", sdk/"deps/ct.layers"], check=True)


def main(tmp):
    home = tmp/'user'
    build(tmp)
    install_services(host, home, release/'Plugins', services=['gui', 'mcp'])
    with Client(host, home=home, mode="isolated") as c:
        for file in [release/'Plugins/ct.media.cti', release/'Plugins/ct.layers.cti',
                     release/'Plugins/ct.canvas.image.cti', tmp/'guest.swatches.cti', tmp/'guest.glint.cti']:
            c.call("install", path=str(file))
        c.call("env.create", environment=name)
        s = c.call("open", environment=name)["space"]

        def call(op, **kw):
            return c.call(op, space=s, **kw)

        rows = [dict(name="轮廓", level=36, alpha=128), dict(name="反光", clip=True, coverage=128),
                dict(name="反光", level=233, coverage=80)]
        art = call("create", plugin="guest.swatches", title="原画", values=dict(layers=rows))["id"]
        saved = call("read", id=art)["value"]["layers"]
        base, eye, other = [r["$id"] for r in saved]
        report = {"selected":eye}
        canvas = dict(width=4, height=2)

        def image(obj, keys=None, region=None, *, scene=None):
            request = dict(canvas)
            kwargs = {}
            if scene is None and obj in (art, adjust):
                kwargs["player"] = "guest.swatches"
            if keys:
                request["layerKeys"] = keys
            if region:
                request["region"] = region
            r = c.call("observe", space=scene or s, id=obj, request=request,
                       delivery=dict(encoding="rgba"), **kwargs)
            data = base64.b64decode(r["rgba"])
            assert len(data)==32
            return [list(data[k:k+4]) for k in range(0,32,4)]

        def shot(title):
            return call("create", plugin="ct.canvas.image", title=title,
                        values=dict(source=art, layer=eye))["id"]

        adjust = None
        close, wide = shot("特写"), shot("全景")
        origin = image(art,[eye])
        assert image(close) == image(wide) == origin
        report["initial"] = origin
        rev = call("read", id=close)["revision"]
        steps = [
            {"op":"create", "as":"lift", "plugin":"guest.glint", "title":"特写高光",
             "values":dict(source=art, layer=eye, strength=24)},
            {"op":"rebind","id":close,"path":"/source","from":art,"to":"lift"},
            {"op":"patch","id":close,"patches":[dict(op="replace",path="/layer",value=eye)]}
        ]

        def insert():
            trial = call("transaction", revision=rev, steps=steps, preview=True)
            assert trial["revision"] == rev
            assert image(close) == image(wide) == origin
            done = call("transaction", revision=rev, steps=steps)
            assert trial["ids"] == done["ids"]
            assert done["revision"] == rev+1
            return done["ids"]["lift"]

        adjust = insert()
        assert image(close) != image(wide)
        call("undo", revision=rev+1)
        assert image(close) == image(wide) == origin
        call("redo", revision=rev+2)
        assert call("read", id=close)["value"]["source"] == adjust

        def verify_pixels(level, alpha):
            expected = [[v,v,v,a] for v,a in ((level,alpha),(103,alpha))*2+
                        ((level,alpha//4),(103,alpha//4))*2]
            assert image(close) == expected, (image(close),expected)
            assert image(adjust,[eye]) == image(adjust,[eye,eye]) == expected
            assert image(wide) == image(art,[eye])
            assert image(wide)[0] == [207,207,207,alpha]
            assert image(adjust,[other]) == image(art,[other])
            assert image(adjust,[base]) == image(art,[base])
            keys = [row["$id"] for row in call("catalog",id=art,collection="layers")["items"]]
            assert image(adjust) == image(adjust,keys[::-1])
            assert image(adjust) != image(art)
            tile = image(adjust, [eye], dict(x=1,y=1,width=2,height=1))
            assert tile == [[0,0,0,0]]*5 + expected[5:7]+[[0,0,0,0]]
            return image(close)

        report["adjusted"] = verify_pixels(219,64)
        request = dict(canvas, layerKeys=[eye], styleOnly=True)
        style = call("observe", id=adjust, stats=True, request=request)
        assert style["stats"]["bytes"] == 0
        assert [r["$id"] for r in style["summary"]["layers"]] == [base,eye]
        assert style["summary"]["layers"][0]["dependency"]
        report["style"] = style["summary"]
        report["styleBytes"] = style["stats"]["bytes"]
        trace = call("observe",id=close,stats=True,request=canvas,delivery=dict(encoding="rgba"))
        chain = trace["stats"]["samples"]
        assert [r["id"] for r in chain] == [art,adjust,close]
        assert all(r["request"]["layerKeys"] == [eye] for r in chain[:2])
        report["samples"] = chain

        def catalog():
            items = call("catalog",id=adjust,collection="layers")["items"]
            assert items == call("catalog",id=art,collection="layers")["items"]
            return items

        report["oldCatalog"] = catalog()
        additions = [saved[2], dict(name="边光",level=96,coverage=60), saved[0],
                     dict(saved[1],name="眼部高光",coverage=192)]
        call("write", id=art, revision=call("read",id=art)["revision"],
             values=dict(layers=additions))
        changed = catalog()
        assert len(changed) == 4 and changed[0]["$id"] == other
        assert changed[-1] == {"$id":eye,"name":"眼部高光"}
        report["newCatalog"] = changed
        report["newMask"] = verify_pixels(219,96)
        updated = call("read", id=art)
        try:
            call("write", id=art, revision=updated["revision"],
                 values=dict(layers=updated["value"]["layers"][:-1]))
        except ToolError as exc:
            assert exc.payload['err'] == 'DanglingMember', exc.payload
            report["blockedDeletion"] = exc.payload
            print(exc.payload)
        else:
            raise AssertionError("允许删除被引用图层")
        assert call("read", id=art)==updated
        call("undo",revision=updated["revision"])
        assert catalog() == report["oldCatalog"]
        verify_pixels(219,64)
        call("redo",revision=updated["revision"]+1)
        assert catalog()==changed
        verify_pixels(219,96)

        # 相同图层键来自另一份稿件时，每一跳都需要明确确认。
        revision = call("read", id=art)["revision"]
        replace = [
            {"op":"copy","from":art,"as":"otherArt"},
            {"op":"patch","id":"otherArt","patches":[
                dict(op="replace",path=f"/layers/@{eye}/level",value=191)]},
            {"op":"rebind","id":adjust,"path":"/source","from":art,"to":"otherArt"},
            {"op":"patch","id":adjust,"patches":[dict(op="replace",path="/layer",value=eye)]}
        ]
        try:
            call("transaction", revision=revision, steps=replace, preview=True)
        except ToolError as exc:
            assert exc.payload['err'] == 'RebindRequired', exc.payload
            report["sameKey"] = exc.payload
        else:
            raise AssertionError("同键换原稿时未确认下游选择")
        replace.append({"op":"patch","id":close,"patches":[dict(op="replace",path="/layer",value=eye)]})
        rebound = call("transaction", revision=revision, steps=replace)
        assert catalog() == changed
        assert image(close)[0] == [199,199,199,96]
        assert image(wide)[0] == [207,207,207,96]
        call("undo", revision=rebound["revision"])
        verify_pixels(219,96)
        report["beforeGui"] = call("env.flush")

    def inspector(filename, steps, *options):
        targets = tmp/(filename+".json")
        script = f"id:composition/{adjust};id:tab/inspector;{steps}targets:{targets}"
        snapshot = proof/(filename+".png")
        result = subprocess.run([programs/'cutrans', '--studio', '--silent', '--environment', name,
                                 f'--nanoui-script={script}', f'--nanoui-snapshot={snapshot}', *options],
                                env=dict(os.environ,CUTRANS_HOME=str(home)), text=True,
                                capture_output=True,timeout=90)
        if result.returncode:
            print(result.stdout[:800], result.stderr[-750:])
        result.check_returncode()
        data = json.loads(targets.read_text())
        return {r["id"]:r["value"] for r in data if r["id"].startswith("field/")}

    report["gui"] = inspector("glint", "id:reset/strength;id:inspector/undo;id:inspector/redo;")
    assert report["gui"]["field/layer"] == "眼部高光"
    assert report["gui"]["field/strength"] == "16"
    print(report["gui"])

    with Client(host, home=home, mode="isolated") as c:
        s = c.call("open", environment=name)["space"]
        info = call("read", id=adjust)
        assert info["value"] == dict(source=art,layer=eye,strength=16)
        report["afterGui"] = verify_pixels(215,96)
        assert catalog()==changed
        report["guiRevision"] = call("env.flush")["savedRevision"]
        assert report["guiRevision"] == report["beforeGui"]["revision"]+3

    folder = home/"Environments"/name/"Compositions"
    cut = folder/f"{adjust}.cut"
    text = json.loads(cut.read_bytes())
    text["values"]["strength"] = -24
    cut.write_text(json.dumps(text,ensure_ascii=False))
    original = folder/f"{art}.cut"
    backup = original.read_bytes()
    broken = json.loads(backup)
    broken["values"]["layers"].pop()
    original.write_text(json.dumps(broken,ensure_ascii=False))
    try:
        with Client(host, home=home, mode="isolated") as c:
            c.call("open", environment=name)
    except ToolError as exc:
        assert exc.payload['err'] == 'DanglingMember', exc.payload
        report["cutDeletion"] = exc.payload
        print(exc.payload)
    else:
        raise AssertionError("离线删除引用层后仍能打开")
    assert json.loads(original.read_bytes()) == broken
    original.write_bytes(backup)
    with Client(host, home=home, mode="isolated") as c:
        s = c.call("open", environment=name)["space"]
        assert catalog()==changed
        report["afterCut"] = verify_pixels(195,96)
        report["cutRevision"] = call("env.flush")["savedRevision"]
        assert report["cutRevision"] == report["guiRevision"]+1

        # 先占用 1 号，再复制两处引用。目标环境中只应有一份共享原稿。
        c.call("env.create", environment="副本")
        dest = c.call("open", environment="副本")["space"]
        c.call("create", space=dest, plugin="guest.swatches", title="占号")
        copied = c.call("env.copy", space=dest, roots=[close,wide], **{"from":s})
        ids = copied["map"]
        assert len(ids) == 4 and ids[str(art)] != art
        report["copied"] = ids
        c.call("env.flush",space=dest)
    with Client(host, home=home, mode="isolated") as c:
        dest = c.call("open", environment="副本")["space"]
        for obj, parent in [(close,adjust), (adjust,art), (wide,art)]:
            values = c.call("read", space=dest, id=ids[str(obj)])["value"]
            assert values["layer"] == eye and values["source"] == ids[str(parent)]
        assert image(ids[str(close)],scene=dest) == report["afterCut"]
        assert image(ids[str(wide)],scene=dest)[0] == [207,207,207,96]
    report["guiAfterCut"] = inspector("after-cut", "resize:980x660;", "--nanoui-dark")
    assert report["guiAfterCut"]["field/strength"] == "-24"
    assert report["guiAfterCut"]["field/layer"] == "眼部高光"
    (proof/"results.json").write_text(json.dumps(report,ensure_ascii=False,indent=2))
    print("验证通过",proof)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as folder:
        main(Path(folder))
