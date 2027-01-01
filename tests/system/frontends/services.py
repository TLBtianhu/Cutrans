"""Install independent LLVM services on an empty host and switch bindings live."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from frontends.runtime import Peer

ROOT = Path(__file__).resolve().parents[3]

SLOW = r"""
#include "Cutrans.h"
#include <stdio.h>
#include <unistd.h>
CTV ct_service(CT *c, CTV input) {
    const char *mark = c->text(c->get(input,"begin"));
    const char *resume = c->text(c->get(input,"resume"));
    if (mark && resume) {
        FILE *f = fopen(mark, "wb");
        if (!f) return c->fail(c,"cannot announce entry");
        fclose(f);
        int tries = 1000;
        while (access(resume, F_OK) != 0 && --tries) usleep(10000);
        if (!tries) return c->fail(c,"blocked during replacement");
    }
    return c->str(c,"a.draw");
}
"""


def check(config, work):
    sdk = work / "SDK"
    shutil.copytree(config.sdk, sdk)
    env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work),
               CUTRANS_HOME=str(work / "profile"), TMPDIR=str(work) + "/")
    if config.runtime:
        env["CUTRANS_RUNTIME"] = str(config.runtime)
    env.pop("CUTRANS_PROVIDERS", None)

    def package(name, services, uses=(), requires=(), code=None):
        source = work / name
        source.mkdir()
        manifest = dict(abi=49, name=name, title=name, services=services)
        if uses:
            manifest["uses"] = uses
        if requires:
            manifest["requires"] = requires
        (source / "plugin.json").write_text(json.dumps(manifest))
        (source / "plugin.c").write_text(code or
            '#include "Cutrans.h"\nCTV ct_service(CT *c, CTV input) { return c->str(c,"' + name + '"); }\n')
        path = work / (name + ".cti")
        libs = [part for dep in requires for part in ("--lib", work / dep)]
        subprocess.run([sys.executable, "-B", sdk / "pack.py", source, path, *libs],
                       cwd=work, env=env, check=True, timeout=90)
        return cmd("install", path=str(path))

    def cmd(op, **args):
        return dict(op=op, args=args)

    def send(*commands, **environment):
        raw = "".join(json.dumps(c) + "\n" for c in commands)
        out = subprocess.run([config.host, "run", "--isolated"], cwd=work, env=dict(env, **environment),
                             capture_output=True, input=raw, text=True, timeout=60, check=True)
        results = [json.loads(row) for row in out.stdout.splitlines()]
        assert len(results) == len(commands), (out.stdout, out.stderr)
        for q, result in zip(commands, results):
            if q["op"] != "service.call":
                assert "err" not in result, (q, result)
            if q["op"] == "service.list":
                expected = [dict(service=p["service"], name=p["name"])
                            for p in result["providers"] if p["available"]]
                assert expected == result["services"], result
                for p in result["providers"]:
                    assert (not p["selected"] or p["available"]) and (not p["available"] or p["enabled"]), p
                    assert p["available"] == (p["error"] is None and p["detail"] is None), p
        return results

    def call(service, name=None):
        return cmd("service.call", service=service, input={}, **({"name": name} if name else {}))

    def selected(items):
        result = [p["name"] for p in items["providers"] if p["selected"]]
        assert len(result) <= 1, items
        return result[0] if result else None

    ui_key, draw_key, shape_key, layout_key = "test.ui", "test.draw", "test.shape", "test.layout"
    ui = package("desk.main", [ui_key], [draw_key, layout_key])
    draw = package("a.draw", [draw_key], [shape_key], code=SLOW)
    back = package("b.shape", [shape_key], [draw_key])
    alt = package("z.flat", [draw_key, layout_key, "test-draw", "Test.Draw", "home"])
    base = package("y.base", [shape_key, layout_key, "test-draw", "Test.Draw", "home"])
    hard = package("a.hard", [layout_key], requires=["z.flat"])
    inspect_ui = cmd("service.list", service=ui_key)
    inspect_draw = cmd("service.list", service=draw_key)
    inspect_layout = cmd("service.list", service=layout_key)
    proof = {"sha256": hashlib.sha256(config.host.read_bytes()).hexdigest()}
    empty, _, _, missing, reason = send(cmd("service.list"), ui, draw, inspect_ui, call(ui_key))
    assert empty == {"services": [], "providers": []}, empty
    row, = missing["providers"]
    assert row["enabled"] and not row["available"] and row["error"] == reason["err"] == "MissingService", reason
    assert all(s in row["detail"] and s in reason["message"] for s in (ui_key, draw_key, shape_key)), reason
    proof["transitive_missing"] = row
    _, cyclic, error = send(back, inspect_draw, call(ui_key))
    assert error["err"] == "ServiceDependencyCycle" and not cyclic["services"], (error, cyclic)
    proof["cycle"] = error
    _, fallback, active, value, rejected = send(alt, inspect_draw, inspect_ui, call(ui_key), call(draw_key, "a.draw"))
    assert selected(fallback) == "z.flat" and selected(active) == value["value"] == "desk.main", fallback
    assert rejected["err"] == "ServiceDependencyCycle", rejected
    proof["cycle_with_alternative"] = fallback

    # Author preference, package replacement and a service with a real
    # package dependency all change on the same connection.
    _, _, _, old, _, switched, value, still_active, _, available, reopened = send(
        cmd("uninstall", plugin="b.shape"), base, hard, call(draw_key),
        cmd("plugin.set", plugin="a.draw", enabled=False), inspect_draw, call(draw_key), call(ui_key),
        cmd("uninstall", plugin="a.draw"), inspect_draw, call(draw_key))
    assert old["value"] == "a.draw" and selected(switched) == value["value"] == "z.flat", switched
    assert switched["providers"][0]["error"] == "PluginDisabled" and still_active["value"] == "desk.main", switched
    assert selected(available) == reopened["value"] == "z.flat" and len(available["providers"]) == 1, available
    assert send(call(ui_key))[0]["value"] == "desk.main"
    proof["replacement_after_removal"] = available

    _, _, forced, explicit, automatic, wrong = send(
        draw, cmd("plugin.set", plugin="a.draw", enabled=True), inspect_draw,
        call(draw_key, "a.draw"), call(draw_key), call(draw_key, "y.base"),
        CUTRANS_PROVIDERS=json.dumps({draw_key: "z.flat"}))
    assert selected(forced) == automatic["value"] == "z.flat" and explicit["value"] == "a.draw", forced
    assert wrong["err"] == "MissingService" and "y.base" in wrong["message"], wrong
    bad, ui_problem, one, two = send(inspect_draw, inspect_ui, call(draw_key), call(draw_key, "a.draw"),
                                     CUTRANS_PROVIDERS=json.dumps({draw_key: "unknown.draw"}))
    assert selected(bad) is None and len(bad["services"]) == 2 and two["value"] == "a.draw", bad
    assert one["err"] == "MissingService" and "unknown.draw" in ui_problem["providers"][0]["detail"], ui_problem
    proof["strict_environment_choice"] = ui_problem
    choices = {draw_key: "a.draw", "test-draw": "z.flat", "Test.Draw": "y.base"}
    values = send(*(call(key) for key in choices), call("home"), CUTRANS_PROVIDERS=json.dumps(choices))
    assert [v["value"] for v in values] == [*choices.values(), "y.base"], values
    proof["distinct_keys"] = values
    for invalid in ("", "[]", "{", '{"test.draw":"one","test.draw":"two"}', '{"x":1}', '{"?":"one"}', '{"x":""}'):
        result, = send(call(draw_key), CUTRANS_PROVIDERS=invalid)
        assert result["err"] == "InvalidProviders", (invalid, result)
    proof["invalid_preferences"] = True

    _, hard_ready, disabled, _, partial, explicit, value = send(
        cmd("plugin.set", plugin="z.flat", enabled=False), inspect_layout, call(draw_key, "z.flat"),
        cmd("uninstall", plugin="z.flat"), inspect_layout, call(layout_key, "a.hard"), call(ui_key))
    assert selected(hard_ready) == "a.hard" and disabled["err"] == "PluginDisabled", (hard_ready, disabled)
    assert selected(partial) == "y.base" and explicit["err"] == "MissingDependency", (partial, explicit)
    assert "z.flat" in explicit["message"] and value["value"] == "desk.main", (explicit, value)
    proof["missing_package_fallback"] = partial

    # Hold an actual JIT call on one connection. Its image must outlive
    # removal, and another caller must not wait for that provider to return.
    send(alt, cmd("plugin.set", plugin="z.flat", enabled=True))
    launch = dict(exe=config.host, settings=dict(cwd=work, env=env))
    begin, resume = work / "begin", work / "resume"
    with Peer(launch, "serve") as owner:
        assert selected(owner.send(inspect_draw)) == "a.draw"
        with Peer(launch, "run", "--attach") as peer, ThreadPoolExecutor(1) as pool:
            pending = pool.submit(peer.call, "service.call", service=draw_key,
                                  input=dict(begin=str(begin), resume=str(resume)))
            try:
                until = time.monotonic() + 8
                while not begin.exists():
                    assert not pending.done() and time.monotonic() < until, "old service never entered"
                    time.sleep(.01)
                owner.call("uninstall", plugin="a.draw")
                replacement = owner.send(call(draw_key))
                assert replacement["value"] == "z.flat" and not pending.done(), replacement
            finally:
                resume.touch()
            assert pending.result(timeout=5)["value"] == "a.draw"
    proof["running_provider_survived_removal"] = True
    return proof


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", type=Path, required=True)
    parser.add_argument("--runtime", type=Path)
    parser.add_argument("--sdk", type=Path, default=ROOT / "sdk")
    config = parser.parse_args()
    for key in ("host", "runtime", "sdk"):
        if getattr(config, key):
            setattr(config, key, getattr(config, key).resolve(strict=True))
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as directory:
        results = check(config, Path(directory))
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / "services38.json"
    proof.write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print("Service dependencies, live replacement, transitive diagnostics and reopen passed.", proof)
