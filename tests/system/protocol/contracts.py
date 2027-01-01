"""Check the generated public catalog against both entry points and replay the manual."""
import argparse
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services

ROOT = Path(__file__).resolve().parents[3]


def fence(text, kind):
    return text.split("```" + kind + "\n", 1)[1].split("\n```", 1)[0]


def service_setup(host, work, env, kit):
    """Verify explicit SDK installation and check failures before the first mutation."""
    from client import install_services

    source = Path(os.environ.get("CUTRANS_SERVICES", host.resolve().parents[3] / "Plugins"))
    catalog = json.loads((source / "index.json").read_bytes())
    tmp = work / "service-source"
    profile = work / "empty-profile"
    tmp.mkdir()
    names = {"ct.mcp", "ct.gui", "ct.timeline", "ct.ui.schema", "ct.ui.canvas"}
    for name in names:
        file = source / (name + ".cti")
        shutil.copyfile(file, tmp / file.name)
    # Present the consumer before its dependencies. No business packages are here.
    index = {name: catalog[name] for name in sorted(names)}
    def use(*services, home=profile, context=env):
        (tmp / "index.json").write_text(json.dumps(index))
        return install_services(host, home, tmp, env=context, services=services)

    def command(home, op, *, context=env, **args):
        response = subprocess.check_output([host, "run", "--isolated"], text=True, cwd=work,
            input=json.dumps(dict(op=op, args=args)) + "\n", timeout=30,
            env=dict(context, CUTRANS_HOME=str(home)))
        result = json.loads(response)
        assert "err" not in result, result
        return result

    assert use() == []
    bad = [("ct.gui", "requires", ["missing.package"]), ("ct.gui", "uses", []),
           ("ct.gui", "installWith", {"unknown": "ct.ui.canvas"}),
           ("ct.gui", "target", "any"), ("ct.ui.canvas", "target", "unknown"),
           ("ct.ui.schema", "sha256", "0" * 64)]
    for package, field, wrong in bad:
        original = index[package][field]
        index[package][field] = wrong
        try:
            use("mcp", "gui")
        except ValueError as exc:
            assert package in str(exc)
        else:
            raise AssertionError("invalid provider accepted")
        index[package][field] = original
        assert not (profile / "Packages").exists()
    invalid_pins = ["", "[]", '{"canvas":42}', '{"home":"bad name"}', '{"x":"a","x":"b"}']
    for value in invalid_pins:
        try:
            use("gui", context=dict(env, CUTRANS_PROVIDERS=value))
        except ValueError as exc:
            assert "InvalidProviders" in str(exc), exc
        else:
            raise AssertionError("invalid provider map accepted")
        assert not (profile / "Packages").exists()
    gui = use("gui")
    assert set(gui) == names - {"ct.mcp"} and gui[-1] == "ct.gui"
    rows = command(profile, "service.list")["providers"]
    assert {p["name"] for p in rows if p["selected"]} == set(gui) - {"ct.timeline"}, rows
    assert all(p["available"] and p["error"] is None and p["detail"] is None for p in rows)
    missing = dict(env, CUTRANS_PROVIDERS='{"canvas":"missing.canvas"}')
    for context, kind, provider in [(missing, "MissingService", "missing.canvas"),
                                    (env, "PluginDisabled", "ct.ui.canvas")]:
        if kind == "PluginDisabled":
            command(profile, "plugin.set", plugin=provider, enabled=False)
        try:
            use("gui", context=context)
        except ValueError as exc:
            assert kind in str(exc) and provider in str(exc), exc
        else:
            raise AssertionError("unavailable service silently replaced")
    rows = {p["name"]: p for p in command(profile, "service.list")["providers"]}
    assert not rows["ct.ui.canvas"]["enabled"] and not rows["ct.gui"]["available"], rows
    command(profile, "plugin.set", plugin="ct.ui.canvas", enabled=True)
    assert use("mcp") == ["ct.mcp"]
    assert {p.name for p in (profile / "Packages").iterdir()} == names

    # Bootstrap from an unrelated provider with only the base command present.
    author = work / "alternate.canvas"
    author.mkdir()
    (author / "plugin.json").write_text(json.dumps(dict(name=author.name, title="Alternate", abi=46,
                                  services=["canvas", "home", "demo.stroke", "demo-stroke"])))
    (author / "plugin.c").write_text("""
#include "Cutrans.h"
CTV ct_service(CT *c, CTV v) {
    double w=c->number(c->get(v,"width")), h=c->number(c->get(v,"height"));
    double aspect=c->number(c->get(v,"aspect"));
    if (!(w>0 && h>0 && aspect>0)) return c->fail(c,"bad viewport");
    CTV out=c->object(c);
    c->put(c,out,"x",c->num(c,0));
    c->put(c,out,"y",c->num(c,0));
    c->put(c,out,"width",c->num(c,w < h*aspect ? w : h*aspect));
    c->put(c,out,"height",c->num(c,h < w/aspect ? h : w/aspect));
    return out;
}
""")
    package = work / "alternate.cti"
    subprocess.run([sys.executable, "-B", kit / "pack.py", author, package], check=True, env=env,
                   cwd=work, timeout=90, stdout=subprocess.DEVNULL)
    other = work / "alternate-profile"
    command(other, "install", path=str(package))
    reused = use("gui", home=other)
    assert reused == ["ct.timeline", "ct.ui.schema", "ct.gui"], reused
    assert use("canvas", home=other) == ["ct.ui.canvas"]
    command(other, "uninstall", plugin="ct.ui.canvas")
    assert use("gui", home=other) == ["ct.timeline", "ct.gui"]
    rows = command(other, "service.list")["providers"]
    assert {p["name"] for p in rows if p["selected"]} == {*reused, author.name} - {"ct.timeline"}, rows
    assert {p.name for p in (other / "Packages").iterdir()} == {*reused, author.name}
    # Service names are exact. Neither the profile path nor a pin for a name
    # containing a dot should influence another service.
    choice = dict(env, CUTRANS_PROVIDERS='{"demo.stroke":"missing.provider"}')
    rows = command(other, "service.list", context=choice)["providers"]
    selection = {p["service"]: p["selected"] for p in rows if p["name"] == author.name}
    assert selection == {"canvas": True, "home": True, "demo.stroke": False, "demo-stroke": True}, rows
    actual = command(other, "service.call", service="canvas", input=dict(width=200, height=100, aspect=1))
    assert actual["value"] == dict(x=0, y=0, width=100, height=100), actual
    return dict(gui=gui, mcp=["ct.mcp"], badCatalogRejected=len(bad), alternateProvider=author.name,
                installedWithAlternate=reused, missingExplicitRejected=True, disabledPreserved=True,
                exactSelections=selection, badProviderMapsRejected=len(invalid_pins))


def run(work, sdk, host, desktop, runtime):
    # Run the commands in an independent author directory with the documented
    # relative paths, including the actual Zig example and manifest in the docs.
    kit = shutil.copytree(sdk, work / "SDK")
    sys.path.insert(0, str(kit))
    from client import Client
    import protocol
    import mock
    env = dict(os.environ, CUTRANS_HOME=str(work / "home"), HOME=str(work),
               CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/")
    env.pop("CUTRANS_PROVIDERS", None)
    if runtime:
        env["CUTRANS_RUNTIME"] = str(runtime)
    else:
        env.pop("CUTRANS_RUNTIME", None)

    def output(command):
        return subprocess.check_output(command, env=env, cwd=kit, text=True, timeout=90)

    def python(*args):
        return output([sys.executable, "-B", *args])

    python("protocol.py", "--check")
    # A stale public document or validator must fail the same preflight used
    # during freezing. Mutate only this independent SDK copy.
    generated = ("Tools.md", "validator/reference.zig", "Spec.md", "Automation.md", "Mock.md")
    for name in generated:
        target = kit / "docs" / name if name.endswith(".md") else kit / name
        saved = target.read_bytes()
        if name == "Spec.md":
            changed = saved.replace(b"identity", b"mistyped")
        elif name == "Automation.md":
            changed = saved.replace(b"transport/seek", b"transport/wrong")
        elif name == "Mock.md":
            changed = saved.replace(b"--locate /source", b"--locate /wrong")
        else:
            changed = saved + b"unexpected change\n"
        target.write_bytes(changed)
        probe = subprocess.run([sys.executable, "-B", "protocol.py", "--check"], cwd=kit,
                               env=env, text=True, capture_output=True, timeout=10)
        assert probe.returncode != 0 and name in probe.stderr, probe
        target.write_bytes(saved)
    rows = json.loads(python("protocol.py"))
    entries = {item["name"]: item["inputSchema"] for item in rows}
    assert len(entries) == len(rows) and json.loads(python("protocol.py", "locate")) in rows
    for name, schema in protocol.REQUESTS.items():
        assert entries[name]["properties"]["request"] == schema
    q = mock.location_request("/source", {})
    for key, field in protocol.LOCATION["properties"].items():
        if "default" in field:
            assert q[key] == field["default"]
    valid = dict(collection="tracks", key="lead")
    mock.check_positions([dict(position=dict(t=2), member=valid, label="主唱", branch="intro")], q)
    errors = 0
    for bad in [dict(position={}, label="\0"), dict(position={}, label=" \n"), dict(position={}, member="lead"),
                dict(position={}, member=dict(valid, collection="@")), dict(position={}, member=dict(valid, extra=True)),
                dict(position={}, member=dict(valid, key="k"*65)), dict(position={}, x=1),
                dict(position={}, confirm=0), dict(position=True), dict(t=0)]:
        try:
            mock.check_positions([bad], q)
        except ValueError:
            errors += 1
        else:
            raise AssertionError(bad)

    shift = work / "shift"
    shift.mkdir()
    manual = (kit / "docs/Mock.md").read_text().split("## 单独验证引用定位", 1)[1]
    (shift / "plugin.zig").write_text(fence(manual, "zig"))
    (shift / "plugin.json").write_text(fence(manual, "json"))
    examples = []
    for line in fence(manual, "sh").splitlines():
        cmd = shlex.split(line)
        assert cmd[:3] == ["python3", "-B", "mock.py"]
        result = json.loads(python(*cmd[2:]))
        examples.append(result["result"]["positions"][0]["position"]["t"])
    assert examples == [10, 12], examples
    report = dict(tools=len(rows), mockTimes=examples, rejected=errors, driftRejected=generated)
    if host:
        # Add an explicit transport to each numeric-only example for the
        # desktop round trip. The simulator above uses the unmodified manual.
        declaration = json.loads((shift / "plugin.json").read_bytes())
        declaration["presentation"] = dict(transport=True)
        (shift / "plugin.json").write_text(json.dumps(declaration))
        origin = work / "origin"
        origin.mkdir()
        (origin / "plugin.json").write_text(json.dumps(dict(name="demo.origin", title="Origin", abi=46,
            presentation=dict(transport=True),
            requires=["demo.shift"], projection="demo.clock", schema=dict(type="object", fields={}))))
        (origin / "plugin.c").write_text('#include "Cutrans.h"\nCTV ct_render(CT *c, CTV v) { '
                                         'CTV p=c->object(c); c->put(c,p,"t",c->get(c->request,"t")); return p; }\n')
        python("pack.py", shift, work / "shift.cti")
        python("pack.py", origin, work / "origin.cti", "--lib", shift)
        report["services"] = service_setup(host, work, env, kit)
        prepare_services(host, env["CUTRANS_HOME"], env=env)
        client = Client(host, mode="isolated")
        client.env = env
        with client as c:
            assert c.tools() == rows
            for pkg in ("shift", "origin"):
                c.call("install", path=str(work / (pkg + ".cti")))
            c.call("env.create", environment="协议示例")
            s = c.call("open", environment="协议示例")["space"]
            leaf = c.call("create", space=s, plugin="demo.origin")["id"]
            inner = c.call("create", space=s, plugin="demo.shift", values={"source": leaf})["id"]
            outer = c.call("create", space=s, plugin="demo.shift", values={"source": inner})["id"]
            report["mcpTimes"] = [c.call("locate", space=s, id=outer, path="/source",
                                         request=req)["positions"][0]["position"]["t"] for req in protocol.SHIFT]
            assert report["mcpTimes"] == examples
            slot = dict(space=s, observer="author", viewId="double")
            for comp in (outer, inner):
                c.call("nav.enter", **slot, id=comp, path="/source")
            result = c.call("nav.back", **slot, request={"sync": True, "position": {"t": protocol.SEEK_SECONDS}})
            assert result["position"]["t"] == 10.5
            result = c.call("nav.back", **slot, request={"sync": True})
            assert (result["id"], result["depth"], result["position"]["t"]) == (outer, 0, 12.5), result
            report["mcpSync"] = result["position"]["t"]
            revision = c.call("env.flush", space=s)["savedRevision"]
        if desktop:
            client = Client(desktop, mode="isolated")
            client.env = env
            with client as c:
                assert c.tools() == rows
            doc = (kit / "docs/Automation.md").read_text().split("<!-- generated navigation -->", 1)[1]
            script = shlex.split(fence(doc, "sh"))[0].split("=", 1)[1]
            assert script == ";".join(protocol.ROUND_TRIP)
            proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / "protocol.png"
            view = json.loads(output([desktop, "--studio", "--silent", "--environment", "协议示例",
                                      "--nanoui-snapshot=" + str(proof),
                                      f"--nanoui-script=id:composition/{outer};{script}"]))
            assert (view["id"], view["depth"], view["time"], view["revision"]) == (outer, 0, 12.5, revision), view
            assert not view["message"], view
            report.update(guiSync=view["time"], unchangedRevision=revision)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk", type=Path, default=ROOT / "sdk")
    parser.add_argument("--host", type=Path)
    parser.add_argument("--desktop", type=Path)
    parser.add_argument("--runtime", type=Path)
    opt = parser.parse_args()
    if opt.desktop and not opt.host:
        parser.error("--desktop requires --host")
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as temp:
        report = run(Path(temp), *[p.resolve() if p else None for p in
                                  (opt.sdk, opt.host, opt.desktop, opt.runtime)])
        result = json.dumps(report, ensure_ascii=False)
        (Path(os.environ["CUTRANS_PROOF_DIR"]) / "protocol.json").write_text(result + "\n")
        print(result)
