"""Generate a take in NanoUI, then read the saved content through MCP.

Use the signed release, its local Packages and the same proof directory as
voice_resources.py. It supplies the independent PCM reference for this test.
"""
import argparse
import base64
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

import voice_instances as v
from voice_resources import model_path


def run(args, tmp):
    sys.path.insert(0, str(args.release / "SDK"))
    from client import Client, install_services
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    baseline = json.loads((proof / "voice-resources.json").read_bytes())
    bindir = args.release / "Cutrans 0.49.app/Contents/MacOS"
    desktop = sha256((bindir / "cutrans").read_bytes()).hexdigest()
    assert desktop == baseline["desktop"]
    assert sha256((bindir / "cutrans-headless").read_bytes()).hexdigest() == baseline["executable"]
    title = "配音交叉试验"

    def client(mode="isolated"):
        c = Client(bindir / "cutrans-headless", home=tmp / "home", mode=mode)
        c.env.update(HOME=str(tmp), TMPDIR=str(tmp) + "/", CFFIXED_USER_HOME=str(tmp))
        c.env.pop("CUTRANS_RUNTIME", None)
        return c

    install_services(bindir / "cutrans-headless", tmp / "home", args.release / "Plugins", env=client().env)
    with client() as c:
        for package in ("ct.media", *v.GSV_PACKAGES):
            src, = (args.packages / package).glob("*/package.json")
            c.call("install", path=str(src.parent))
        c.call("install", path=str(model_path(args, tmp)))
        c.call("env.create", environment=title)
        space = c.call("open", environment=title)["space"]
        row = {"$id": "one", "text": "大家好，欢迎来到海边。"}
        voice = c.call("create", space=space, plugin="ct.tts", values=dict(segments=[row]))["id"]
        rev = c.call("env.flush", space=space)["revision"]

    generate = [
        "id:tab/inspector", "id:action/synthesize",
        "id:argument/synthesize/field/provider", f"id:argument/synthesize/option/provider/{v.GSV}",
        "id:argument/synthesize/field/options/sample",
        "id:argument/synthesize/option/options/sample/ct.speech.samples%2Faishell3_0011",
        "id:argument/synthesize/field/options/model", "id:argument/synthesize/option/options/model/ct.speech.models%2Fturbo",
        f"snap:{proof}/tts-args.png", "id:submit/synthesize", "live:0.3", "id:tab/tasks",
        f"live:{args.seconds}", f"targets:{tmp}/pending.json", f"snap:{proof}/tts-pending.png",
    ]
    def rows(stage):
        return json.loads((tmp / (stage + ".json")).read_bytes())

    def token():
        # A background preparation may already have its own discard action.
        # Only a generated take awaiting adoption has a commit button.
        key, = [r["id"].split("/")[1] for r in rows("pending")
                if r["available"] and r["id"].startswith("job/") and r["id"].endswith("/commit")]
        return key

    def buttons(stage):
        prefix = f"job/{token()}/"
        return sorted(r["label"] for r in rows(stage) if r["available"] and r["id"].startswith(prefix))

    def prepared(stage):
        return {r["id"] for r in rows(stage) if r["id"].startswith("prepare/")}

    def generate_and(steps, label, expected_revision):
        script = generate + steps + ["live:0.5", f"targets:{tmp}/{label}.json"]
        cmd = [bindir / "cutrans", "--studio", "--silent", "--environment", title, "--id", str(voice),
               "--nanoui-dark", f"--nanoui-snapshot={proof}/tts-{label}.png", "--nanoui-script=" + ";".join(script)]
        with subprocess.Popen(cmd, env=client().env, cwd=tmp, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as app:
            try:
                if label == "removed":
                    deadline = time.monotonic() + 60 + args.seconds
                    while not (tmp / "accepted.json").exists():
                        if app.poll() is not None:
                            raise AssertionError(app.communicate())
                        assert time.monotonic() < deadline
                        time.sleep(.02)
                    # Remove exactly the accepted record over a live connection.
                    # Clicking "移除记录" without an id is ambiguous here.
                    key = token()
                    with client("attach") as c:
                        current, = c.call("env.list")["spaces"]
                        c.call("job.discard", space=current["space"], job=key)
                out, err = app.communicate(timeout=60 + args.seconds)
            finally:
                if app.poll() is None:
                    app.terminate()
                    app.wait(timeout=8)
        if app.returncode:
            raise AssertionError((out[-500:], err[-900:]))
        assert buttons("pending") == sorted(["预览", "采纳", "丢弃结果"]), buttons("pending")
        assert not buttons(label), buttons(label)
        assert prepared("pending") <= prepared(label)
        state = json.loads(out)
        assert not state["message"] and state["revision"] == expected_revision, state

    generate_and(["click:丢弃结果"], "discarded", rev)
    with client() as c:
        space = c.call("open", environment=title)["space"]
        discarded = c.call("read", space=space, id=voice)
        assert discarded["revision"] == rev and not discarded["value"]["segments"][0]["asset"]
    generate_and(["click:采纳", "live:0.5", f"targets:{tmp}/accepted.json", f"snap:{proof}/tts-accepted.png",
                  "live:3.0"], "removed", rev + 1)
    assert buttons("accepted") == ["移除记录"], buttons("accepted")

    with client() as c:
        space = c.call("open", environment=title)["space"]
        accepted = c.call("read", space=space, id=voice)
        assert accepted["revision"] == rev + 1, accepted
        recipe = json.loads(accepted["value"]["segments"][0]["recipe"])
        assert accepted["value"]["segments"][0]["provider"] == recipe["provider"] == v.GSV
        assert recipe["model"] == "ct.speech.models/turbo"
        assert recipe["sample"] == "ct.speech.samples/aishell3_0011" and not recipe["adapter"]
        result = c.call("observe", space=space, id=voice, request=dict(t=0, frames=48000 * 6, rate=48000))
        raw = base64.b64decode(result["audio"], validate=True)
        audio = raw[raw.index(b"data") + 8:]
        assert len(audio) == 48000 * 6 * 4 and not any(audio[-48000*4:])
        digest = sha256(audio[:48000*4]).hexdigest()
        full = sha256(audio).hexdigest()
        assert digest == baseline["takes"][0]["pcm"]
        assert full == baseline["takes"][0]["fullPcm"]
        report = dict(desktop=desktop, model=recipe["model"], sample=recipe["sample"],
                      pending=buttons("pending"), accepted=buttons("accepted"),
                      preparationsKept=len(prepared("pending")), removedById=token(),
                      afterDiscard=discarded["revision"], afterRemoval=accepted["revision"],
                      pcm=digest, fullPcm=full, before=rev, after=accepted["revision"])
        (proof / "voice-gui.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
        print(report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=lambda s: Path(s).resolve(), required=True)
    parser.add_argument("--packages", type=lambda s: Path(s).resolve(), required=True)
    parser.add_argument("--models", type=lambda s: Path(s).resolve())
    parser.add_argument("--seconds", type=int, default=14, help="后台任务实等秒数，请为低速设备留足时间")
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        run(parser.parse_args(), Path(tmp))
