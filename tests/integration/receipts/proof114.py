"""Recheck signed build 114 against the records on the machine that ran it.

For a clean run, start with tests/integration/README.md. This checks evidence,
including content from build 113, and does not build, sign or install anything.
"""
from hashlib import sha256
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
EVIDENCE = ROOT / ".local/task-records"
BASE = ROOT / "out/releases/Cutrans 0.49 · 构建 114"
RECORDS = {}


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def read(task, name):
    path = EVIDENCE / task / "proof" / (name + ".json")
    raw = path.read_bytes()
    RECORDS[str(path.relative_to(EVIDENCE))] = sha256(raw).hexdigest()
    return json.loads(raw)


def release(base=BASE, task="main49", distribution="ver49"):
    stamp = json.loads((base / "frozen.json").read_bytes())
    check(stamp == read(task, "freeze"), "Freeze receipt mismatch")
    check(len(stamp["acceptance"]["tools"]) == 102, "Unexpected protocol surface")
    check(all(digest(base / "SDK" / path) == sha for path, sha in stamp["sdk"].items()), "SDK changed")
    matrix = read(task, "factory-matrix")
    check(matrix["binaries"] == dict(host=stamp["headless"], desktop=stamp["binary"],
                                     runtime=stamp["compiler"]), "Different programs in factory test")
    summary = matrix["summary"]
    check((summary["packages"], summary["compositions"], summary["editors"]) == (123, 63, 31)
          and summary["themes"] == ["light", "dark"] and summary["desktopMatchesMCP"]
          and summary["noWrite"], "Incomplete desktop coverage")
    delivered = read(distribution, "release-plugins")
    check(delivered["sdk"] == stamp["archive"] and delivered["packages"] == summary["packages"]
          and delivered["factory"] == digest(base / "Plugins/index.json"), "Plugin index or SDK mismatch")
    check(len(read("valid49", "capability-sdk")["rejected"]) >= 29, "Missing rejection cases")
    return stamp


def speech(stamp, base=BASE, prefix=""):
    providers = read("speech49", prefix + "voice-provider")
    lightweight = providers["light"]
    key = "ct.tts"
    cti = base / "Plugins/ct.tts.cti"
    installed, = (base / "Packages" / key).glob("*/ct.tts.cti")
    sha = digest(cti)
    check(cti.read_bytes() == installed.read_bytes(), "Published TTS CTI changed")
    manifest = json.loads(json.loads(cti.read_bytes())["manifest"])
    check(set(manifest["requires"]) == {"ct.media", "ct.speech"}, "Backend present in direct dependencies")
    check(manifest["actions"]["synthesize"]["capability"] == "ct.speech.synthesis", "Missing action capability")
    check(providers["host"] == stamp["headless"] and lightweight["tts"] == sha
          and all(providers[k]["installed"][key] == sha for k in ("cpu", "mlx")), "Different TTS archive")
    check(set(lightweight["dependencies"]) == {"ct.media", "ct.speech", key}
          and set(lightweight["installedWithoutVoices"]) == {"ct.mcp", "ct.media", "ct.speech",
                                                               key, "ct.wav", "demo.pulse"}, "Unexpected engine")
    previous = read("mlx111", "signed113/voice-resources")
    current = read("speech49", prefix + "voice-resources")
    def hashes(record):
        result = {}
        for row in record["takes"]:
            check(row["pcm"] == row["preview"], "Preview differs from accepted PCM")
            identity = row["model"], row["adapter"]
            check(result.setdefault(identity, row["fullPcm"]) == row["fullPcm"], "Inconsistent synthesis")
        return result
    check(len(hashes(previous)) == 3 and hashes(previous) == hashes(current), "GSV5 output changed since 113")
    check(current["emptyModel"] == "RequiredSelection" and current["reopenedAfterUninstall"]
          == current["takes"][-1]["pcm"], "Implicit default or playback still coupled")
    gui = read("speech49", prefix + "voice-gui")
    check(gui["desktop"] == stamp["binary"] and gui["fullPcm"] == current["takes"][0]["fullPcm"],
          "Signed UI did not reproduce the full take")
    return sha


def interactions(stamp, task="main49", version="signed114/", meter=""):
    def record(task, name):
        item = read(task, name)
        check(item["host"] == stamp["headless"] and item["desktop"] == stamp["binary"], name)
        return item
    form = record(task, "action-forms")
    check(form["result"]["value"]["source"] == "test.caption.b" and form["replacement"], "Stale provider draft")
    menu = record("query49", version + "menu-refresh")
    for group in ("pick", "local"):
        check(menu[group]["menuReads"] == 2 and menu[group]["menuReused"] == 10, "Menu dependencies")
    block = record("query49", version + "value-readout")["ranged"]
    check(block["totalBytes"] > 65536 and block["pages"] == 32 and block["edited"] > block["revision"]
          and "987654.125" in block["tail"], "Incomplete observation")
    detail = record("diagnostic49", version + "diagnostic-detail")
    check(not detail["baseline"] and detail["bytes"] > 6000, "Shortened diagnostic")
    queries = record("meter49", meter + "runtime-resources")["runtime"]["queries"]
    check("entries" not in queries["summary"] and len(queries["pages"]) >= 9 and queries["rejected"] >= 30,
          "Resource query boundary")


def sound(stamp, version="signed114/"):
    index = read("play49", version + "functional/index")
    check(index["desktop"] == stamp["binary"] and len(index["results"]) >= 7
          and all(row["exit"] == 0 for row in index["results"]), "Incomplete playback suite")
    report = read("play49", version + "functional/audition")
    check(report["gui"] == stamp["binary"] and report["host"] == stamp["headless"] and report["passed"],
          "Playback identity")
    for mode, frames in (("single", 1), ("tail", 3073), ("silence", 14400), ("right", 48000)):
        status = report[mode]
        check(status["phase"] == "completed" and status["consumedFrames"] == status["lengthFrames"] == frames,
              f"{mode}: content range")
    check(report["left"]["phase"] == "stopped", "Cancelling one stream affected its neighbour")


def blind(tts):
    a, b, c, d, e, f = [read(name + "blind49", "result")
                         for name in ("voice", "options", "domain", "func", "pool", "late")]
    check(a["ct_tts"]["cti"] == b["cti"]["ct.tts"] == tts, "Independent callers used different TTS")
    check(not any(name.startswith(("ct.mlx", "ct.speech.")) for name in a["packages"])
          and a["reopened_after_uninstall"], "External voice required")
    check(set(a["on_disk"]) == set(b["dependencies"]) == {"ct.tts", "ct.speech", "ct.media"},
          "Generation-only dependency leaked into work")
    check(len(a["checks"]) == 6 and all(x["native_bit_equal"] and x["max_projection_error"] == 0
                                        for x in a["checks"]), "Synthesizer output mismatch")
    paths = EVIDENCE / "voiceblind49/proof"
    check({digest(p) for p in paths.glob("*.wav")} == {x["wav_sha256"] for x in a["checks"]},
          "Missing recorded utterances")
    check(a["word_test"]["shared_suffix_frames"] > 0 and a["word_test"]["moved_frames"] > 0,
          "No text or order test")
    check(b["errors"]["removedBeforeCommit"] == "StaleJob" and b["errors"]["wrongType"] == "ResourceFormatMismatch",
          "Incorrect selected resource")
    check(0 < c["inFlight"]["before"] < c["inFlight"]["after"] < 1
          and c["rejected"]["overwrite"] == "StaleJob" and c["withoutProviders"]["revision"] == 6,
          "Background selection race")
    outputs = [d["versions"][version]["output"] for version in ("Base", "Weight", "Curve")]
    check([o["answer"] for o in outputs] == [446, 448, 469]
          and len({o["panelDigest"] for o in outputs}) == 1, "Transitive change")
    for theme in ("light", "dark"):
        total = e[theme]["combined"]
        check(total["creates"] == 387 and total["hits"] == 129 and e[theme]["cleared"]["bytes"] == 0,
              "Instance accounting")
    check(f["cold"]["consumedFrames"] == 14413 and f["wall300ms"]["consumedFrames"] == 0,
          "Content length confused with wall time")
    # Build 114 stopped device delivery but failed to cancel the cold constructor.
    check(f["afterWall"]["whenClosed"]["creating"] == 1, "Missing reproduction of orphaned work")


def main():
    stamp = release()
    tts = speech(stamp)
    interactions(stamp)
    sound(stamp)
    blind(tts)
    print(json.dumps(dict(build=stamp["version"], tts=tts, checked=len(RECORDS), reports=RECORDS), indent=2))


if __name__ == "__main__":
    main()
