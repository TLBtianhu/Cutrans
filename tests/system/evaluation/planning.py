"""Compare the public creation plan with committed results and actual demand."""
import json
import os
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import install_packages, prepare_services
from packages.availability import refused
from client import Client


def check(work, host, runtime, plugins):
    prepare_services(host, work / 'home', runtime=runtime, services=("mcp", "encode.wav"))
    client = Client(host, home=work / "home", mode="isolated")
    client.env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/",
                      CUTRANS_HOME=str(work / "home"), CUTRANS_RUNTIME=str(runtime))
    with client as c:
        installed = install_packages(c, plugins, "ct.score", "ct.track.extract", "ct.tracks", "ct.mixer")
        assert "ct.timeline" not in installed and not any(name.endswith(".editor") for name in installed)
        space = c.call("blank")["space"]
        def call(op, **kw):
            return c.call(op, space=space, **kw)
        def make(plugin, **values):
            return call("create", plugin=plugin, values=values)["id"]
        def values(i):
            return call("read", id=i)["value"]
        def row(name, source):
            return {"$id": name, "source": source}
        extract = "ct.track.extract"
        refused(c, "MissingConnection", "create.plan", space=space, plugin=extract)
        book = make("ct.score.sheet", notes=[dict(beat=0, duration=1, pitch=69)])
        voice = make("ct.score", source=book)
        other = make("ct.score", source=book)
        first = make("ct.tracks", tracks=[row("first", voice)])
        second = make("ct.tracks", tracks=[row("one", voice), row("two", other)])
        before = call("state")["revision"]
        plan = call("create.plan", plugin=extract, current=second)
        assert plan["values"]["source"] == second and plan["values"]["track"] == "one", plan
        assert "id" not in plan and before == plan["revision"] == call("state")["revision"]
        override = call("create.plan", plugin=extract, current=second, values={"source":first})
        assert override["values"]["source"] == first and override["values"]["track"] == "first"
        assert call("create.plan", plugin="ct.score", current=book, values={"source":0})["values"]["source"] == 0
        refused(c, "AutoConnectRequired", "create", space=space, plugin=extract, current=first)
        new = call("create", **plan)["id"]
        assert new == second+1 and values(new) == plan["values"]
        refused(c, "StaleRevision", "create", space=space, **plan)
        assert values(call("create", plugin=extract, current=second, autoConnect=True)["id"]) == plan["values"]
        req = {"t":0.125, "rate":44100, "frames":133}
        got = call("observe", id=new, stats=True, request=req)
        plain = call("observe", id=new, request=req)
        assert "stats" not in plain and got["audio"] == plain["audio"]
        stats = got["stats"]
        ids = [v["id"] for v in stats["samples"]]
        assert voice in ids and other not in ids and second in ids and new in ids and first not in ids, stats
        assert stats["bytes"] >= 133*4 and not stats["truncated"] and stats["renders"] == len(ids), stats
        combo = make("ct.tracks", tracks=[row("one", voice),row("two", voice)])
        mixed = make("ct.mixer", tracks=[dict(row("a", combo),member="one"), dict(row("b",combo),member="two")])
        cached = call("observe", id=mixed, stats=True, request=req)["stats"]
        assert cached["memoHits"] > 0, cached
        return dict(plan=plan, stats=stats, memoHits=cached["memoHits"])


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as d:
        result = check(Path(d), *(Path(p).resolve() for p in sys.argv[1:4]))
        (Path(os.environ["CUTRANS_PROOF_DIR"]) / "planning.json").write_text(json.dumps(result,indent=2))
        print("creation, demand and memo hits passed")
