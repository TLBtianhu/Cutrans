"""Compare a long validator diagnostic in MCP, the CUT draft and the inspector.

Use a managed task. The default tests the current frozen release. Supply
--host, --desktop, --sdk and --runtime together for development builds.
--baseline only records the old status bars without opening any details.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import disk
from editing.cut_slow import options, save, sha
from service_fixture import prepare_services


def run(args, work, proof, baseline):
    sys.path.insert(0, str(args.sdk))
    from client import Client, ToolError

    home = work / "profile"
    name = "复核"
    folder = home / "Environments" / name
    env = dict(os.environ, CUTRANS_HOME=str(home), CUTRANS_RUNTIME=str(args.runtime),
               CFFIXED_USER_HOME=str(work), HOME=str(work), TMPDIR=str(work) + "/")
    prepare_services(args.host, home, env=env)
    report = dict(host=sha(args.host), desktop=sha(args.desktop), baseline=baseline)
    message = "\n".join(["请重新选择校准档位。", *[
        f"第 {i} 个测点在档位 7 下超出量程，请核对来源和测量单位。" for i in range(1, 81)
    ], "最后一项 · 可选档位 2、4、6"])
    report["bytes"] = len(message.encode())
    report["sha256"] = hashlib.sha256(message.encode()).hexdigest()
    assert report["bytes"] > 4096
    package = work / "lab.diagnostic"
    package.mkdir()
    abi = json.loads((args.sdk / "example/demo.scale/plugin.json").read_bytes())["abi"]
    save(package / "plugin.json", dict(abi=abi, name=package.name, title="校准",
         projection="lab.settings", formats={"lab.settings": dict(present="value")},
         schema=dict(type="object", fields=dict(level=dict(type="integer", title="档位", default=2)))))
    (package / "plugin.c").write_text(r"""
#include "Cutrans.h"
extern long write(int, const void *, size_t);
CTV ct_render(CT *c, CTV v) { return v; }
CTV ct_validate(CT *c, CTV v) {
    if (c->number(c->get(v, "level")) == 7) {
        const char trace[] = "diagnostic validation\n";
        write(2, trace, sizeof(trace) - 1);
        return c->str(c, """ + json.dumps(message, ensure_ascii=False) + """);
    }
    return NULL;
}
""")
    archive = work / "lab.diagnostic.cti"
    subprocess.run([sys.executable, "-B", args.sdk / "pack.py", package, archive],
                   cwd=work, env=env, stdout=subprocess.DEVNULL, timeout=90, check=True)

    def connection():
        client = Client(args.host, mode="isolated", home=home)
        client.env.update(env)
        return client

    with connection() as c:
        c.call("install", path=str(archive))
        c.call("env.create", environment=name)
        space = c.call("open", environment=name)["space"]
        assert c.call("create", space=space, plugin=package.name)["id"] == 1
        before = c.call("read", space=space, id=1)
        try:
            c.call("write", space=space, revision=before["revision"], id=1, values=dict(level=7))
        except ToolError as exc:
            assert exc.payload["err"] == "PluginValidationFailed", exc.payload["err"]
            assert "lab.diagnostic ct_validate " + message in exc.payload["message"]
            report["mcp"] = exc.payload["err"]
        else:
            raise AssertionError("invalid level accepted")
        assert c.call("read", space=space, id=1) == before
        c.call("env.flush", space=space)

    def controls(path):
        return {r["id"]: r for r in json.loads(path.read_bytes())}

    def page(path, collected):
        rows = controls(path)
        lines = [r for key, r in rows.items() if key.startswith("diagnostic/line/")
                 and r["visiblePixels"]["h"] > 0]
        assert lines and all(r["visiblePixels"] == r["pixels"] for r in lines), (
            path, [r for r in lines if r["visiblePixels"] != r["pixels"]])
        assert all(rows[f"diagnostic/{k}"]["available"] for k in ("first", "last", "close"))
        for line in lines:
            index = int(line["id"].split("/")[-1])
            assert collected.setdefault(index, line["value"]) == line["value"]
        return "".join(row["value"] for row in lines)

    draft = '{"level":7}'
    for scope, theme, edit in (
            ("cut", "dark", f"id:cut/text;chord:cmd+a;type:{draft};id:cut/commit"),
            ("inspector", "light", "id:field/level;type:7;key:enter")):
        status = work / "status.json"
        first = work / "first.json"
        last = work / "last.json"
        again = work / "again.json"
        reopened = work / "reopened.json"
        back = work / "back.json"
        pages = [work / f"scroll-{i}.json" for i in range(8)]
        shot = proof / f"{scope}.png"
        steps = ["resize:640x490", "live:0.45", f"id:tab/{scope}", "live:0.3", edit,
                 "live:0.55", f"targets:{status}"]
        if not baseline:
            steps += [f"id:{scope}/diagnostic", "live:0.1", f"targets:{first}", "hover:320,240"]
            steps += [f"scroll:-264;targets:{path}" for path in pages]
            steps += ["id:diagnostic/last", f"targets:{last}", f"snap:{shot}",
                      "id:diagnostic/first", f"targets:{again}", "id:diagnostic/close",
                      "click:详情", f"targets:{reopened}", "key:escape", f"targets:{back}"]
        stamp = disk.stamp(folder)
        proc = subprocess.run([args.desktop, "--studio", "--silent", "--environment", name, "--id", "1",
                               f"--nanoui-{theme}", f"--nanoui-snapshot={shot if baseline else work / 'end.png'}",
                               "--nanoui-script=" + ";".join(steps)],
                              cwd=work, env=env, capture_output=True, text=True, timeout=60)
        assert not proc.returncode, proc.stderr[-1000:]
        state = json.loads(proc.stdout)
        assert not state["layoutIssue"] and state["revision"] == before["revision"]
        assert state["localEdits"] == dict(conflicts=0, drafts=1, pending=0), state["localEdits"]
        validations = proc.stderr.count("diagnostic validation")
        assert validations == 1, (scope, validations)
        assert disk.stamp(folder) == stamp
        visible = controls(status)
        entry = f"{scope}/diagnostic"
        assert (entry in visible) == (not baseline)
        if scope == "cut":
            assert visible["cut/text"]["value"] == draft and visible["cut/commit"]["enabled"]
        else:
            assert visible["field/level"]["value"] == "7"
        report[scope] = dict(revision=state["revision"], details=entry in visible,
                             validations=validations, localEdits=state["localEdits"])
        if baseline:
            continue
        assert visible[entry]["available"]
        collected = {}
        head, tail = page(first, collected), page(last, collected)
        for path in pages:
            page(path, collected)
        assert head == page(again, collected) == page(reopened, collected) and head != tail
        assert sorted(collected) == list(range(len(collected))), sorted(collected)
        whole = "".join(collected[i] for i in range(len(collected)))
        assert whole.endswith("lab.diagnostic ct_validate " + message)
        assert "lab.diagnostic ct_validate " in head and message.splitlines()[0] in head
        assert tail.endswith(message.splitlines()[-1]) and message.splitlines()[-1] not in head
        restored = controls(back)
        assert "diagnostic/close" not in restored and restored[entry]["available"]
        if scope == "cut":
            assert restored["cut/text"]["value"] == draft and restored["cut/commit"]["enabled"]
        else:
            assert restored["field/level"]["value"] == "7"
            assert restored["inspector/problem"]["value"] == "/level"
        report[scope].update(first=head.splitlines()[0], last=tail.splitlines()[-1],
                             lines=len(collected), fullMatch=True, closed=True)
    with connection() as c:
        space = c.call("open", environment=name)["space"]
        assert c.call("read", space=space, id=1) == before
        report["reopened"] = before["value"]
    save(proof / "diagnostic-detail.json", report)
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--baseline", action="store_true")
    flags, rest = parser.parse_known_args()
    sys.argv[1:] = rest
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        run(options(), Path(tmp), Path(os.environ["CUTRANS_PROOF_DIR"]), flags.baseline)
