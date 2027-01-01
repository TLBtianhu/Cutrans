"""A three-layer VIEW survives disabled and missing packages across processes."""
import argparse
from copy import deepcopy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from views.view_files import Check, LENS, MAIN, extent, replace, settings, stamp, write_text


def gauge(n):
    return dict(type="probe.gauge/index", value={"n": n})


def paths(row, entry):
    result = {}
    for w in row["warnings"]:
        # Opening the whole file can report findings from several entries.
        if w.get("entry") != entry:
            continue
        path = w["path"]
        assert path not in result and w["preserved"] is True, w
        result[path] = (w["code"], w["subject"])
    return result


class Recovery(Check):
    def __init__(self, host, sdk, runtime, mcp, work):
        super().__init__(host, sdk, runtime, mcp, work)
        # A second provider stays available under a different instance name.
        folder = work / "probe.gauge"
        folder.mkdir()
        typ = dict(type="object", fields={"n": dict(type="integer", min=0)})
        write_text(folder / "plugin.json", dict(name=folder.name, title="Gauge", abi=49,
                                                viewTypes={"index": typ}))
        archive = work / "probe.gauge.cti"
        subprocess.run([sys.executable, "-B", sdk / "pack.py", folder, archive],
                       check=True, cwd=work, env=self.env, timeout=120)
        self.archives.append(archive)
        self.entry = "inspection"

    def make(self, a):
        a.call("env.create", environment="site")
        space = a.call("open", environment="site")["space"]
        key = dict(MAIN, space=space)
        self.ids = []
        for i in range(4):
            values = dict(rows=[{"$id": k, "name": "Stop"} for k in ("north", "east", "west")],
                          source=self.ids[-1] if i else 0, marker=i)
            self.ids.append(a.call("create", space=space, plugin="probe.board", title="Map", values=values)["id"])
        self.ids.reverse()
        self.revision = a.call("env.flush", space=space)["savedRevision"]
        self.tree = self.home / "Environments" / "site"
        self.work_files = stamp(self.tree)
        self.projection = a.call("observe", space=space, id=self.ids[0])["value"]
        a.call("view.create", **key, id=self.ids[0])
        for i, target in enumerate(self.ids[:3]):
            if i:
                a.call("nav.enter", **key, id=self.ids[i - 1], path="/source")
            a.call("view.update", **key, states=dict(main=extent(10 + i), gauge=gauge(i)),
                   position={"station": str(i)})
            a.call("view", **key, id=target, editor=LENS,
                   settings=dict(row="north", pin="west", remote="east", guides=i != 1))
        a.call("view.store", **key, entry=self.entry)
        a.call("view.save", **key, name="layers")
        a.call("view.remember", space=space, items=[MAIN])
        a.call("view.flush")
        self.original = self.saved_doc(a)
        assert self.original["active"] == self.entry
        self.parked, = (k for k, doc in self.original["entries"].items()
                        if k != self.entry and doc["target"] == self.ids[2])
        current = self.original["entries"][self.entry]
        assert len(current["trail"]) == 2
        for i, layer in enumerate([*current["trail"], current]):
            assert layer["states"] == dict(main=extent(10 + i), gauge=gauge(i)), layer
            assert layer["editor"] == LENS and layer["editors"][LENS]["remote"] == "east", layer
            assert layer["sources"][LENS] == {"/source#stops": [self.ids[i + 1]]}, layer
        self.expected = deepcopy(self.original)
        return key

    def saved_doc(self, c):
        c.call("view.flush")
        doc = c.call("view.saved", name="layers")["document"]
        assert doc == json.loads(self.disk("layers").read_bytes())
        return doc

    def check_work(self, c, key):
        s = key["space"]
        assert c.call("observe", space=s, id=self.ids[0])["value"] == self.projection
        assert c.call("env.status", space=s)["revision"] == self.revision
        assert stamp(self.tree) == self.work_files
        assert self.saved_doc(c) == self.expected

    def read(self, c, key, *, axes=True, lens=True, disabled=False):
        v = c.call("view.read", **key)
        active = self.expected["entries"][self.entry]
        assert v.get("name") == "layers" and v["document"] == dict(active, environment=self.expected["environment"]), v
        mounted = c.call("view.attach", **key)
        available = {name: item for name, item in active["states"].items() if axes or name != "main"}
        assert mounted["states"] == available, mounted
        found = paths(v, self.entry)
        expected = {}
        for prefix in ("/trail/0", "/trail/1", ""):
            if not axes:
                expected[prefix + "/states/main"] = ("MissingPackage", "probe.axes/range")
            if not lens or not axes or disabled:
                code = "PluginDisabled" if disabled else ("MissingDependency" if lens else "MissingPackage")
                expected[prefix + "/editors/probe.lens~1main"] = (code, LENS)
        assert found == expected, (found, expected, v.get("warnings"))
        return v

    def disable(self, a, b):
        key = self.make(a)
        # Disconnect every client before changing availability. The named
        # view is still owned by the session, along with its parked parents.
        a.call("view.detach", **key)
        b.call("plugin.set", plugin="probe.lens", enabled=False)
        b.call("view.attach", **key)
        self.report["disabled"] = paths(self.read(b, key, disabled=True), self.entry)
        self.check_work(b, key)

    def hot(self, a, b):
        key = dict(MAIN, space=a.call("open", environment="site")["space"])
        opened, = a.call("view.resume", space=key["space"])["views"]
        assert paths(opened, self.entry) == self.report["disabled"]
        b.call("view.attach", **key)
        self.read(b, key, disabled=True)
        a.call("plugin.set", plugin="probe.lens", enabled=True)
        b.call("view.recall", **key, entry=self.entry)
        self.read(a, key)
        # Looking at a parked entry cannot change a stroke in progress.
        drawable = a.call("observe", **key, id=self.ids[2], editor=LENS,
                          request=dict(width=80, height=32), delivery=dict(encoding="none"))
        stroke = dict(key, observation=drawable["observation"])
        a.call("pointer", **stroke, phase="down", x=47, y=5)
        assert b.call("view.attach", **key)["busy"] == "gesture"
        idle = b.call("view.read", **key, entry=self.parked)
        assert not idle["warnings"] and idle["document"]["states"]["main"] == extent(12)
        assert a.call("pointer", **stroke, phase="drag", x=56, y=5)["preview"]
        a.call("pointer", **stroke, phase="cancel")
        self.report["parkedReadDuringStroke"] = True
        # The editor is still installed. Removing its dependency also unmounts
        # the editor but keeps every private field and original source ID.
        a.call("uninstall", plugin="probe.axes")
        v = self.read(b, key, axes=False)
        self.report["dependencyOnly"] = paths(v, self.entry)
        self.reject("nameCollision", b, "view.update", "UnavailableViewField",
                    **key, states=dict(main=gauge(4)))
        for name, location, value in (
            ("instance", "/states/main/value/start", 17),
            ("editor", "/trail/1/editors/probe.lens~1main/remote", "north"),
            ("source", "/sources/probe.lens~1main/~1source#stops/0", self.ids[1]),
        ):
            self.reject(name, b, "view.patch", "UnavailableViewField", **key,
                        patches=[replace(location, value)], token=v["token"])
        self.check_work(a, key)
        a.call("uninstall", plugin="probe.lens")
        self.read(b, key, axes=False, lens=False)
        b.call("view.update", **key, position={"station": "hot"}, states=dict(gauge=gauge(9)))
        expected = self.expected["entries"][self.entry]
        expected["position"] = {"station": "hot"}
        expected["states"]["gauge"] = gauge(9)
        v = self.read(a, key, axes=False, lens=False)
        a.call("view.patch", **key, token=v["token"],
               patches=[replace("/trail/1/states/gauge/value/n", 81)])
        expected["trail"][1]["states"]["gauge"] = gauge(81)
        self.hot_warnings = paths(self.read(b, key, axes=False, lens=False), self.entry)
        parked = b.call("view.read", **key, entry=self.parked)
        assert paths(parked, self.parked) == self.hot_warnings
        self.reject("parkedInstance", b, "view.patch", "UnavailableViewField", **key,
                    entry=self.parked, token=parked["token"], patches=[replace("/states/main/value/start", 9)])
        b.call("view.patch", **key, entry=self.parked, token=parked["token"],
               patches=[replace("/position/station", "parked")])
        self.expected["entries"][self.parked]["position"] = {"station": "parked"}
        assert a.call("view.entries", **key)["active"] == self.entry
        self.check_work(a, key)
        self.report["uninstalled"] = self.hot_warnings

    def cold(self, a, b):
        key = dict(MAIN, space=a.call("open", environment="site")["space"])
        opened, = a.call("view.resume", space=key["space"])["views"]
        assert paths(opened, self.entry) == self.hot_warnings
        b.call("view.attach", **key)
        assert paths(self.read(b, key, axes=False, lens=False), self.entry) == self.hot_warnings
        parked = b.call("view.read", **key, entry=self.parked)
        assert parked["document"]["position"]["station"] == "parked"
        assert paths(parked, self.parked) == self.hot_warnings
        self.report["parked"] = self.parked
        self.check_work(a, key)
        b.call("view.update", **key, position={"station": "cold"})
        current = self.expected["entries"][self.entry]
        current["position"] = {"station": "cold"}
        axes, lens = self.view_plugins
        a.call("install", path=str(axes))
        a.call("view.recall", **key, entry=self.entry)
        self.read(b, key, lens=False)
        b.call("view.update", **key, states=dict(main=extent(54)))
        current["states"]["main"] = extent(54)
        self.check_work(a, key)
        a.call("install", path=str(lens))
        b.call("view.recall", **key, entry=self.entry)
        self.read(a, key)
        assert settings(a, key) == dict(row="north", pin="west", remote="east",
                                        guides=True, window=extent(54)["value"])
        self.check_work(b, key)
        self.report["partialRecovery"] = dict(gauge=9, start=54, remote="east")

    def verify(self, a, b):
        key = dict(MAIN, space=a.call("open", environment="site")["space"])
        assert not a.call("view.resume", space=key["space"])["warnings"]
        b.call("view.attach", **key)
        self.read(b, key)
        self.check_work(a, key)
        # A retargeted reference must stop recovery and prevent any automatic
        # replacement of the original document, even on owner shutdown.
        a.call("view.detach", **key)
        b.call("view.close", **key)
        self.before_redirect = self.disk("layers").read_bytes()
        mod = a.call("patch", space=key["space"], id=self.ids[1], revision=self.revision,
                     patches=[replace("/source", self.ids[3])])
        a.call("env.flush", space=key["space"])
        row = a.call("view.open", **key, name="layers", autosave=True)
        assert row["id"] == self.ids[1], row
        assert any(w["code"] == "StaleReference" and not w["preserved"] and
                   w["path"].endswith("/trail/1/path") for w in row["warnings"]), row
        a.call("view.update", **key, position={"station": "unlinked"})
        a.call("view.flush")
        assert self.disk("layers").read_bytes() == self.before_redirect
        self.report["redirect"] = dict(revision=mod["revision"], stoppedAt=row["id"])

    def run(self):
        with self.runtime(install=self.archives) as (a, b):
            self.disable(a, b)
        assert json.loads(self.disk("layers").read_bytes()) == self.expected
        with self.runtime() as (a, b):
            self.hot(a, b)
        assert json.loads(self.disk("layers").read_bytes()) == self.expected
        with self.runtime() as (a, b):
            self.cold(a, b)
        assert json.loads(self.disk("layers").read_bytes()) == self.expected
        with self.runtime() as (a, b):
            self.verify(a, b)
        assert self.disk("layers").read_bytes() == self.before_redirect
        self.report.update(entries=len(self.original["entries"]), layerCount=3,
                           unchangedRevision=self.revision, unchangedFiles=len(self.work_files),
                           identicalHotCold=True, redirectFileIntact=True)
        return self.report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--release", type=Path, default=Path("."))
    for arg in ("sdk", "host", "runtime", "mcp"):
        parser.add_argument("--" + arg, type=Path)
    opts = parser.parse_args()
    host = (opts.host or next(opts.release.glob("Cutrans *.app/Contents/MacOS/cutrans-headless"))).resolve()
    runtime = (opts.runtime or opts.release / "Runtime/libcutrans-llvm.dylib").resolve()
    mcp = (opts.mcp or opts.release / "Plugins/ct.mcp.cti").resolve()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        work = Path(tmp)
        sdk = work / "SDK"
        shutil.copytree(opts.sdk or opts.release / "SDK", sdk)
        sys.path.insert(0, str(sdk))
        report = Recovery(host, sdk, runtime, mcp, work).run()
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / "missing42.json"
    write_text(proof, report)
    print("PASS", proof)


if __name__ == "__main__":
    main()
