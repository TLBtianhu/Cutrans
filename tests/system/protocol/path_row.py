"""Build a Zig plugin outside the repository to exercise the translated C path helper."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services


ZIG = r'''
const ct = @import("cutrans");
export fn ct_render(raw: *ct.CT, _: ct.Value) ct.Value {
    return raw.fail.?(raw, "unexpected render");
}
export fn ct_locate(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    var path = raw.text.?(c.get(raw.request, "path"));
    const start = path;
    if (c.pathRow(values, &path, "track") != null or path != start) return c.fail("partial field matched");
    const track = c.pathRow(values, &path, "tracks");
    const clip = c.pathRow(track, &path, "clips");
    if (clip == null or !ct.equal(path, "/source")) return c.fail("missing clip source");
    var bad: [*c]const u8 = "/clips/@gone/source";
    if (c.pathRow(track, &bad, "clips") != null or !ct.equal(bad, "/clips/@gone/source")) return c.fail("missing key");
    bad = "/clips/0/source";
    if (c.pathRow(track, &bad, "clips") != null or !ct.equal(bad, "/clips/0/source")) return c.fail("index matched");
    bad = "/clips/@intro";
    if (c.pathRow(null, &bad, "clips") != null) return c.fail("null parent");
    if (c.pathRow(track, &bad, "clips") == null or !ct.equal(bad, "")) return c.fail("terminal key");
    const out = raw.array.?(raw) orelse return null;
    const point = c.object() orelse return null;
    const pos = c.locationHit(point) orelse return null;
    const owner = c.locationKey(raw.request, "tracks") orelse return c.fail("missing tracks key");
    if (!c.matches(track, "$id", @import("std").mem.span(raw.text.?(owner)))) return c.fail("wrong member");
    if (c.locationKey(raw.request, "wrong") != null) return c.fail("wrong collection");
    c.put(pos, "member", c.locationMember("tracks", owner));
    if (!c.putNumber(point, "offset", c.number(c.get(raw.request, "position"), "offset") + c.number(clip, "offset"))) return null;
    raw.append.?(raw, out, pos);
    return out;
}
'''


def run(host, runtime, sdk, work):
    kit = shutil.copytree(sdk, work / "sdk")
    sys.path.insert(0, str(kit))
    from client import Client
    pkg, fmt = "probe.path", "probe.row"

    def rows(**fields):
        return dict(type="array", identity=True, items=dict(type="object", fields=fields))

    clips = rows(source=dict(type="ref", format=fmt, locate="custom"), offset=dict(type="number"))
    manifest = dict(name=pkg, title=pkg, abi=46,
                    formats={fmt: dict(present="opaque", collections=dict(tracks=dict(title="Tracks")))},
                    projection=fmt, publish=dict(tracks=dict(path="/tracks")),
                    schema=dict(type="object", fields=dict(tracks=rows(clips=clips))))
    src = work / pkg
    src.mkdir()
    (src / "plugin.json").write_text(json.dumps(manifest))
    (src / "plugin.zig").write_text(ZIG)
    archive = work / (pkg + ".cti")
    subprocess.run([sys.executable, "-B", kit / "pack.py", src, archive], cwd=work,
                   check=True, stdout=subprocess.DEVNULL)
    prepare_services(host, work / 'home', runtime=runtime)
    c = Client(host, home=work / "home", mode="isolated")
    c.env.update(HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work)+"/", CUTRANS_RUNTIME=str(runtime))
    with c:
        c.call("install", path=str(archive))
        s = c.call("blank")["space"]
        keys = ("picture2", "picture", "k" * 64)
        target = c.call("create", space=s, plugin=pkg, values=dict(tracks=[{"$id": k} for k in keys]))["id"]
        tracks = []
        for track in keys:
            clips = [{"$id": key, "source": target, "offset": 10 * len(tracks) + i}
                     for i, key in enumerate(("intro2", "intro", "x" * 64))]
            tracks.append({"$id": track, "clips": clips})
        owner = c.call("create", space=s, plugin=pkg, values=dict(tracks=tracks))["id"]
        for track in tracks:
            for clip in track["clips"]:
                path = "/tracks/@{}/clips/@{}/source".format(track["$id"], clip["$id"])
                member = dict(collection="tracks", key=track["$id"])
                r = c.call("locate", space=s, id=owner, path=path, request=dict(position=dict(offset=.5), member=member))
                assert r["source"] == target and r["positions"] == [dict(position=dict(offset=.5+clip["offset"]), member=member)], r
    print(json.dumps(dict(zigNestedPaths=9, publicMembers=9, maxKeyLength=64, checkedCursorOnFailure=True)))


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[3]
    with tempfile.TemporaryDirectory(prefix="ct-path-", dir=os.getenv("CUTRANS_SCRATCH_DIR")) as td:
        sdk = Path(sys.argv[3]).resolve() if len(sys.argv) > 3 else root / "sdk"
        run(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), sdk, Path(td))
