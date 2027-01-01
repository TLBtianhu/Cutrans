"""Compare a live inspector draft with MCP while action providers change.

Use the release by default, or pass --sdk, --desktop, --host and --runtime
with CUTRANS_SERVICES pointing to the test service packages.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from editing.cut_slow import options, save, sha
from service_fixture import prepare_services

CALLER = r'''
#include "Cutrans.h"
typedef CTV (*Format)(CT *, CTV, CTV);
CTV ct_render(CT *c, CTV values) { return values; }

CTV ct_action(CT *c, const char *name, CTV values, CTV args) {
    CT *child = NULL;
    Format write = (Format)c->symbol(c, "@test.caption", "caption", &child);
    if (!write || !child) return c->fail(c, "missing provider");
    CTV label = c->get(args, "label");
    CTV text = write(child, label, c->get(args, "options"));
    if (!text) return NULL;
    CTV next = c->clone(c, values);
    c->put(c, next, "text", text);
    c->put(c, next, "label", label);
    c->put(c, next, "source", c->get(args, "provider"));
    return next;
}
'''
PROVIDER = r'''
#include "Cutrans.h"
CTV caption(CT *c, CTV request, CTV options) {
    return c->get(options, "line");
}
'''
A, B = "test.caption.a", "test.caption.b"


def obj(**fields):
    return dict(type="object", fields=fields)


def packages(sdk, work):
    def pack(name, title, code="", release=1, **spec):
        path = work / f"{name}-{release}"
        path.mkdir()
        save(path / "plugin.json", dict(abi=49, name=name, title=title, **spec))
        if code:
            (path / "plugin.c").write_text(code)
        archive = work / (path.name + ".cti")
        command = [sys.executable, "-B", sdk / "pack.py", path, archive]
        for dep in spec.get("requires", []):
            command.extend(["--lib", work / f"{dep}-1"])
        if release > 1:
            archive = work / f"package-{release}"
            files = work / "files"
            files.mkdir()
            (files / "note.txt").write_text("revised")
            command[4] = archive
            command.extend(["--release", str(release), "--files", files])
        subprocess.run(command, cwd=work, check=True, stdout=subprocess.DEVNULL)
        return str(archive)

    contract = pack("test.api", "排版约定", formats={"test.caption": dict(entry="caption")})
    plain = dict(type="string")
    action = dict(title="制作题签", capability="test.caption", args=obj(label=dict(plain, title="备注")))
    caller = pack("test.card", "题签", CALLER, requires=["test.api"], projection="test.content",
                  formats={"test.content": dict(present="value")}, schema=obj(label=plain, text=plain, source=plain),
                  actions=dict(make=action, spare=dict(action, title="只选提供者", args=obj())))
    providers = []
    for name, revision, default, extra in ((A, 1, "初稿", "left"), (B, 1, "居中", "center"), (A, 2, "改版", "left")):
        fields = obj(line=dict(plain, title="题字", default=default),
                     **{extra: dict(type="boolean", title="左对齐" if extra == "left" else "居中对齐")})
        fields["title"] = "排版"
        providers.append(pack(name, "题字", PROVIDER, release=revision, requires=["test.api"],
                              implements={"test.caption": dict(args=fields)}))
    return contract, caller, *providers


def run(args, work, proof):
    sys.path.insert(0, str(args.sdk))
    from client import Client
    from automation import Pause
    home = work / "user"
    env = dict(os.environ, HOME=str(work), TMPDIR=str(work) + "/", CFFIXED_USER_HOME=str(work),
               CUTRANS_HOME=str(home), CUTRANS_RUNTIME=str(args.runtime))
    prepare_services(args.host, home, env=env, services=["mcp", "gui"])
    contract, caller, first, second, update = packages(args.sdk, work)

    def connect(mode="isolated"):
        client = Client(args.host, home=home, mode=mode)
        client.env.update(env)
        return client

    with connect() as c:
        for path in (contract, caller):
            c.call("install", path=path)
        c.call("env.create", environment="cards")
        space = c.call("open", environment="cards")["space"]
        ident = c.call("create", space=space, plugin="test.card")["id"]
        rev = c.call("env.flush", space=space)["revision"]

    def targets(tag):
        return f"targets:{work}/{tag}.json"

    def rows(tag):
        return {r["id"]: r for r in json.loads((work / f"{tag}.json").read_bytes())}

    def launch(theme, steps, expected, pauses=()):
        script = ["resize:840x620", "live:0.4", "id:tab/inspector", *steps, "live:0.4"]
        command = [args.desktop, "--studio", "--silent", "--environment", "cards", "--id", str(ident),
                   f"--nanoui-{theme}", f"--nanoui-snapshot={proof}/forms-{theme}.png",
                   "--nanoui-script=" + ";".join(script)]
        with subprocess.Popen(command, env=env, cwd=work, stdout=subprocess.PIPE) as app:
            try:
                for gate, change in pauses:
                    gate.wait(app)
                    with connect("attach") as c:
                        space = c.call("open", environment="cards")["space"]
                        change(c, space)
                        assert c.call("state", space=space)["revision"] == rev
                    gate.resume()
                output, _ = app.communicate(timeout=40)
            finally:
                if app.poll() is None:
                    app.kill()
                    app.wait()
        assert app.returncode == 0, output[-512:]
        state = json.loads(output)
        assert state["revision"] == expected and not state["message"], state

    prefix = "argument/make/"
    provider = prefix + "field/provider"
    label, line = prefix + "field/label", prefix + "field/options/line"
    key = prefix + "option/provider/"
    assert_form = "submit/make"
    install, replace, disable = Pause(work), Pause(work), Pause(work)
    report = dict(host=sha(args.host), desktop=sha(args.desktop))
    schemas = {}

    def add(c, space):
        for path in (first, second):
            c.call("install", path=path)
        query = dict(space=space, id=ident, action="make")
        report["choices"] = c.call("candidates", **query, path="/provider")["items"]
        for name in ("", A, B):
            result = c.call("candidates", **query, path="", args=dict(provider=name))
            assert result["revision"] == rev and result["kind"] == "action"
            schemas[name] = result["schema"]["fields"]

    def swap(c, space):
        c.call("install", path=update)
        schema = c.call("candidates", space=space, id=ident, path="", action="make", args=dict(provider=A))
        assert schema["schema"]["fields"]["options"]["fields"]["line"]["default"] == "改版"

    def hide(c, space):
        c.call("plugin.set", plugin=A, enabled=False)
        choices = c.call("candidates", space=space, id=ident, path="/provider", action="make")
        assert [x["value"] for x in choices["items"]] == ["", B]

    def choose(name):
        return ["id:" + provider, "id:" + key + name]

    edit = ["id:" + line, "chord:cmd+a", "type:不应转交", "key:enter"]
    launch("dark", ["id:action/spare", targets("spare"), "id:cancel/spare", "id:action/make",
                    "id:" + label, "type:保留备注", "key:enter", targets("empty"), install.step,
                    "live:0.2", "id:" + provider, targets("choices"), "id:" + key + A, targets("first"), *edit,
                    *choose(B), targets("second"), *choose(A), targets("again"), *edit, replace.step,
                    "live:0.2", targets("replaced"), *choose(A), targets("reselected"), disable.step,
                    "live:0.2", targets("disabled")],
           rev, ((install, add), (replace, swap), (disable, hide)))
    assert "argument/spare/field/provider" in rows("spare")
    assert "options" not in schemas[""]
    menu = rows("choices")
    for item in report["choices"]:
        assert menu[key + item["value"]]["label"] == item["label"], item
    assert len({x["label"] for x in report["choices"]}) == 3
    for stage in ("empty", "replaced", "disabled"):
        form = rows(stage)
        assert line not in form and form[label]["value"] == "保留备注"
        assert not form[assert_form]["enabled"], form[assert_form]
        if stage != "empty":
            assert "重新选择" in form["inspector/problem"]["label"]
    for stage, name in (("first", A), ("second", B), ("again", A), ("reselected", A)):
        form = rows(stage)
        fields = schemas[name]["options"]["fields"]
        expected = {prefix + "field/options/" + k for k in fields}
        assert {k for k in form if k.startswith(prefix + "field/options/")} == expected
        assert form[assert_form]["enabled"] and form[label]["value"] == "保留备注"
        assert form[line]["value"] == ("改版" if stage == "reselected" else fields["line"]["default"])
    launch("light", ["id:action/make", "id:" + label, "type:提交备注", "key:enter", *choose(B),
                     f"snap:{proof}/forms-selected.png", "id:submit/make"], rev + 1)
    with connect() as c:
        space = c.call("open", environment="cards")["space"]
        saved = c.call("read", space=space, id=ident)
        assert saved["revision"] == rev + 1
        assert saved["value"] == dict(label="提交备注", source=B, text="居中"), saved
        assert not {A, B}.intersection(c.call("state", space=space)["packages"])
    report.update(result=saved, before=rev, switched=rows("second")[line]["value"],
                  replacement=rows("replaced")["inspector/problem"]["label"])
    save(proof / "action-forms.json", report)
    print("Verified action provider choices, replacement, disablement, defaults, submission and reopen")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        run(options(), Path(tmp), Path(os.environ["CUTRANS_PROOF_DIR"]))
