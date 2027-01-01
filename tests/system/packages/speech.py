#!/usr/bin/env python3
"""Speak lines in a public voice, write them down again, and time a script.

Needs a shelf of complete packages and the models as a package folder. Without
them the test stops and says so. It never uses the network and never plays
anything. The host may not look anywhere else on this Mac."""
import argparse, difflib, json, os, tempfile, time
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services

LINES = ["大家好，欢迎来到海边。", "今天的风很大，我们先去灯塔。", "The show starts in ten minutes."]


def bare(text):
    return "".join(ch for ch in text.lower() if ch.isalnum())


def main():
    p = argparse.ArgumentParser()
    p.add_argument("host", type=Path)
    p.add_argument("runtime", type=Path)
    p.add_argument("packages", type=Path, help="发行目录里的 Packages")
    p.add_argument("models", type=Path, help="大文件夹里 ct.speech.models 的一版")
    o = p.parse_args()
    sdk = Path(os.environ.get("CUTRANS_TEST_SDK", o.host.resolve().parents[3] / "SDK"))
    sys.path.insert(0, str(sdk))
    import client
    if not (sdk / "client.py").samefile(client.__file__):
        p.error("需要同一发行目录的 SDK 客户端")
    packages = ("ct.media", "ct.mlx", "ct.speech", "ct.speech.asr", "ct.speech.assets",
                "ct.speech.gsv5", "ct.speech.samples", "ct.tts", "ct.subtitle")
    for need in (*(o.packages / name for name in packages), o.models / "package.json"):
        if not need.exists():
            p.error(f"缺少 {need}，语音功能没有验证")
    checks = 0

    def check(ok, what):
        nonlocal checks
        if not ok:
            raise AssertionError(what)
        checks += 1

    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"], prefix="cutrans-speech-") as tmp:
        prepare_services(o.host.resolve(), Path(tmp) / "home", runtime=o.runtime, services=["mcp"])
        c = client.Client(o.host.resolve(), home=Path(tmp) / "home", mode="isolated")
        c.env = dict(os.environ, CUTRANS_HOME=tmp + "/home", HOME=tmp, CFFIXED_USER_HOME=tmp, TMPDIR=tmp + "/", CUTRANS_RUNTIME=str(o.runtime.resolve()))
        # Only what lies in the big folder may be found. The packages come in
        # through install, so the old places are closed from the start.
        rules = Path(tmp) / "rules.sb"
        rules.write_text(f'(version 1)(allow default)(deny network*)(deny file-read* (subpath "{Path.home()}/Library/Application Support/Cutrans-49"))')
        c.command = ["/usr/bin/sandbox-exec", "-f", str(rules), *c.command]
        with c:
            for package in packages:
                f, = (o.packages / package).glob("*/package.json")
                c.call("install", path=str(f.parent.resolve()))
            space = c.call("blank")["space"]
            call = lambda tool, /, **k: c.call(tool, space=space, **k)
            value = lambda i: call("read", id=i)["value"]

            def job(i, name, **args):
                j = call("job.start", id=i, name=name, args=args)["job"]
                while (s := call("job.status", job=j))["status"] in ("queued", "running"):
                    time.sleep(0.05)
                if s["status"] != "ready":
                    raise AssertionError(f"{name}: {s.get('error')}")
                call("job.commit", job=j)

            rows = [{"$id": f"line{k}", "text": t, "language": "en-US" if k == 2 else "zh-CN"}
                    for k, t in enumerate(LINES)]
            voice = call("create", plugin="ct.tts", values=dict(segments=rows))["id"]
            provider = "ct.speech.gsv5"

            def choices(key):
                found = call("candidates", id=voice, action="synthesize",
                             path="/options/" + key, args=dict(provider=provider))
                return [r["value"] for r in found["items"] if r["value"]]

            cast = choices("sample")
            check(len(cast) >= 2, "没有示范音色")
            check(not choices("model"), "安装模型前不应出现模型候选")
            try:
                job(voice, "synthesize", provider=provider, options=dict(sample=cast[0]))
            except client.ToolError as exc:
                check("model" in str(exc) or "模型" in str(exc), f"缺模型时没有定位字段，收到 {exc}")
            else:
                raise AssertionError("没有模型也生成了配音")
            c.call("install", path=str(o.models.resolve()))
            model = "ct.speech.models/turbo"
            check(model in choices("model"), "已装模型不可选")
            for k, row in enumerate(rows):
                sample = cast[k % 2]
                job(voice, "synthesize", provider=provider, segment=row["$id"],
                    options=dict(model=model, sample=sample))
                take = value(voice)["segments"][k]
                check(take["provider"] == provider and json.loads(take["recipe"])["sample"] == sample,
                      "生成的音色与选定片段不符")
            call("action", id=voice, name="arrange", args=dict(gap=0.5))
            starts = [s["start"] for s in value(voice)["segments"]]
            check(starts[0] == 0 and starts[1] > 1.5 and starts[2] > starts[1] + 1.5, f"依次排开不对：{starts}")

            captions = call("create", plugin="ct.subtitle", values=dict(audio=voice))["id"]
            job(captions, "recognize")
            cues = value(captions)["cues"]
            # Words that sound the same are the model's to confuse. One wrong
            # character in twenty is what this sentence list may cost.
            heard, said = bare("".join(q["text"] for q in cues)), bare("".join(LINES))
            wrong = sum(max(b - a, d - e) for tag, a, b, e, d in difflib.SequenceMatcher(None, said, heard, False).get_opcodes() if tag != "equal")
            check(wrong / len(said) <= .05, f"听写错了 {wrong} 个字：{[q['text'] for q in cues]}")
            check(all(a["end"] <= b["start"] + .001 for a, b in zip(cues, cues[1:])), "字幕互相重叠")
            check(all(q["words"] and q["words"][0]["start"] < .5 for q in cues), "没有逐字时间")
            for start in starts:
                check(min(abs(q["start"] - start) for q in cues) < .35, f"没有字幕从 {start} 秒附近开始")

            # A sentence nobody says is marked, and the others keep their places.
            job(captions, "follow", text="\n".join([LINES[0], "这一句没有人说过。", LINES[1], LINES[2]]))
            cues = value(captions)["cues"]
            check([bare(q["text"]) for q in cues] == [bare(t) for t in (LINES[0], "这一句没有人说过。", LINES[1], LINES[2])], "文稿被改动")
            check(cues[1]["unsure"] and not cues[0]["unsure"], "没有标出没说过的句子")
            check(abs(cues[0]["start"] - starts[0]) < .35 and abs(cues[2]["start"] - starts[1]) < .35, f"文稿对得不准：{starts} {[(q['start'], q['end'], q['unsure']) for q in cues]}")
    print(f"配音、听写与对齐通过，共 {checks} 项")


if __name__ == "__main__":
    main()
