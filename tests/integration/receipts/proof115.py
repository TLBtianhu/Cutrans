"""Verify the first two 0.49 releases using the original machine's retained test reports."""
import json

import proof114 as prior
from proof114 import ROOT, EVIDENCE, RECORDS, check, digest, read


BASE = ROOT / "out/releases/Cutrans 0.49 · 构建 115"


def compare_archives():
    old = {p.name: p for p in (prior.BASE / "Plugins").glob("*.cti")}
    new = {p.name: p for p in (BASE / "Plugins").glob("*.cti")}
    check(old.keys() == new.keys() and len(new) == 123, "Different factory sets")
    for name, path in new.items():
        check(not path.samefile(old[name]) and path.read_bytes() == old[name].read_bytes(), name)
    data = read("ver115", "cti-114-115")["summary"]
    check(data["sameBytes"] == 123 and data["sameCode"] == 117 and not data["changed"]
          and not data["repository"]["differences"] and not data["offline"]["differences"],
          "Different packages or repository")
    check(all(item.endswith(".md") for item in data["sdkChanged"]), "SDK code changed")


def distribution(stamp):
    clean = read("main115", "standalone")
    for key in ("version", "inputs", "source_tree", "sdk", "app", "compiler", "binary", "headless", "archive"):
        check(clean[key] == stamp[key], f"Independent rebuild differs in {key}")
    empty = read("main115", "offline")
    check(empty["appOnly"] and not empty["explicitRuntime"] and empty["missingEmbeddedRejected"]
          and empty["binary"] == stamp["binary"], "Cold start")
    install = read("ver115", "download/results")
    steps = install["steps"]
    check(install["desktop"] == stamp["binary"] and steps["empty"]["packages"] == 0
          and steps["factory"]["packages"] == 124 and steps["factory"]["status"] == "ready", "GUI installation")
    repo = read("ver115", "repository")
    check(repo["verifiedAllReceipts"] and repo["installed"] == 124 and repo["checks"] >= 189
          and repo["entries"]["ct.tts"] == ["ct.media", "ct.speech", "ct.tts"]
          and repo["resumedObjects"] > 0 and repo["metadataOffsets"]["index.json"] == [0, 0]
          and repo["rejectedOffsets"] == dict(interrupted=[0, 0, 0], malformed=[0], invalid=[0]),
          "Incomplete transfer coverage")
    typed = read("type49", "signed115/typed-calls")
    check(typed["host"] == stamp["headless"] and all(typed[k]["comparison"]["sameExceptLiteralOffsets"]
          for k in ("dynamic", "linked")), "Binding changed generated code")
    report = read("main115", "backend-replace")
    check(report["host"] == stamp["headless"] and report["desktop"] == stamp["binary"], "Backend replacement")
    prepared = read("main115", "preparation")
    check(prepared["host"] == stamp["headless"] and prepared["pressureCancelled"]
          and all(prepared["desktop"][k]["timing"]["status"] == "prepared" for k in ("code", "sample")),
          "Foreground and background preparation")


def authors(stamp, archive, *, base=BASE, task="authors115", baseline=("authors115", "baseline")):
    first = read(*baseline)
    again = read(task, "result")
    folder = EVIDENCE / task / "proof"
    check(again["baseline"]["reportSHA256"] == digest(EVIDENCE / baseline[0] / "proof" / (baseline[1] + ".json"))
          and again["baseline"]["release"] == first["release"], "Different baseline")
    rel = again["release"]
    check(rel["ttsSHA256"] == first["release"]["ttsSHA256"] == archive
          and rel["frozenSHA256"] == digest(base / "frozen.json") and rel["sdkSHA256"] == stamp["archive"]
          and rel["executables"] == {"cutrans": stamp["binary"], "cutrans-headless": stamp["headless"]},
          "Author inputs do not match release")
    check(first["cases"].keys() == again["cases"].keys() and len(again["cases"]) == 6, "Missing group")
    counts = [0, 0, 0]
    for case, result in again["cases"].items():
        previous = first["cases"][case]
        check(result["compared"] and result["GUI"] and result["MCP"], case)
        check(digest(folder / result["report"]) == result["reportSHA256"], case)
        for key in ("ctiSHA256", "sourceSHA256", "GUI", "MCP"):
            check(previous[key] == result[key], f"{case} {key}")
        author = ROOT / "tests/authors" / case
        for name, sha in result["sourceSHA256"].items():
            check(digest(author / name) == sha, name)
        for name, sha in result["screenshots"].items():
            check(digest(folder / case / name) == sha, name)
        for i, key in enumerate(("sourceSHA256", "ctiSHA256", "screenshots")):
            counts[i] += len(result[key])
    check(counts == [50, 21, 20], "Incomplete author evidence")
    solo = read(task, "free_speech/result")
    check(solo["ct_tts"]["cti"] == archive and solo["reopened_after_uninstall"]
          and len(solo["checks"]) == 6, "Synthesizer")
    for row in solo["checks"]:
        check(row["native_bit_equal"] and row["max_projection_error"] == 0
              and digest(folder / "free_speech" / row["file"]) == row["wav_sha256"], row["file"])
    late = read(task, "delayed_source/result")
    for field in ("afterImmediateStop", "afterWall"):
        record = late[field]
        closed = record["whenClosed"]
        check(closed["creates"] == record["beforeStart"]["creates"] and not closed["bytes"]
              and not closed["creating"] and not closed["idle"], field)
    check(late["afterWall"]["whenClosed"]["cancelled"] > late["afterWall"]["beforeStart"]["cancelled"],
          "Cancellation never reached the delayed constructor")


def stopped(stamp):
    failed = read("play49", "signed114/cancel/cancel-instance")
    fixed = read("play49", "signed115/functional/cancel-instance")
    check(failed["package"] == fixed["package"] and failed["script"] == fixed["script"]
          and fixed["host"] == stamp["headless"], "Changed cancellation probe")
    for name in ("alone", "handoff", "leave"):
        old, new = failed["trials"][name], fixed["trials"][name]
        check(not old["passed"] and new["passed"] and new["settledNs"] < old["settledNs"], name)
        check(new["stopped"]["consumedFrames"] == 0 and not new["drained"]["leases"], name)
        if name == "alone":
            check(new["drained"]["cancelled"] == 1 and not new["drained"]["bytes"], name)
        else:
            check(new["other"]["consumedFrames"] == 3073 and new["drained"]["creates"] == 1, name)
    natural = read("play49", "signed115/natural")
    check(natural["host"] == stamp["headless"] and natural["passed"], "Natural completion")


def regression(stamp, base=BASE, task="regression115"):
    report = read(task, "joint-check")
    check(report["desktop"] == stamp["binary"] and report["headless"] == stamp["headless"]
          and report["sdk"] == stamp["archive"] and report["inputs"]["plugins"] == digest(base / "Plugins/index.json"),
          "Regressions did not run on the signed application")
    check(len(report["runs"]) == 13 and len(report["suites"]) >= 37 and report["packages"] == 123
          and all(not t["returncode"] for t in report["runs"]), "Regression suite")
    for name, sha in report["reports"].items():
        check(digest(EVIDENCE / task / "proof" / (name + ".json")) == sha, name)
    stalled = report["timing"]["fiveSeconds"]
    check(stalled["elapsed_ns"] >= 5_000_000_000
          and stalled["received_ns"] < stalled["start_ns"] + stalled["elapsed_ns"]
          and len(stalled["streams"]) >= 2 and all(not s["missing_frames"] for s in stalled["streams"].values()),
          "GUI stall affected playback or MCP")


def comparisons(stamp, base=BASE, folder="signed115/timing/"):
    reference = ROOT / "out/releases/Cutrans 0.48 · 构建 113"
    previous = json.loads((reference / "frozen.json").read_bytes())
    editions = {reference.name: previous, base.name: stamp}
    index = read("play49", folder + "index")
    check(index["desktop"] == stamp["binary"] and index["referenceDesktop"] == previous["binary"],
          "Different desktop programs")
    first = read("play49", folder + "first-block")
    check(first["rounds"] == 4 and len(first["trials"]) == 28 and len(first["inputs"]) == 2,
          "Incomplete first-block measurements")
    tests = [item for item in index["results"] if item["name"] == "device_wake"]
    check([t["edition"] for t in tests] == [reference.name, base.name, base.name, reference.name],
          "Desktop idle order")
    for test in tests:
        data = read("play49", folder + test["files"][0].removesuffix(".json"))
        trial, = data["desktopTrials"]
        check(data["desktop"] == editions[test["edition"]]["binary"] and trial["liveSeconds"] == .3
              and trial["gapNs"] >= 40_000_000_000 and data["silent"], "Desktop interval")
        sound = trial["audio"]
        check(data["passed"] == bool(sound["output_frames"] > 2400 and sound["first_signal_ns"] is not None
              and sound["missing_frames"] == sound["underruns"] == 0 and
              sound["checksum"] == int(trial["referenceChecksum"])), "Manual trial accounting")
    original = read("play49", folder + next(t["files"][0] for t in index["results"]
                    if t["name"] == "device_reuse").removesuffix(".json"))
    if base == BASE:
        check(not original["passed"] and "-10874" in str(index) and not original["lifecycle"]["holding"]["streams"],
              "Missing overlong callback reproduction")
    else:
        check(original["passed"] and len(original["desktopTrials"]) == 7 and len(original["loads"]) == 12
              and original["lifecycle"]["automatic"]["state"] == "closed"
              and original["lifecycle"]["automatic"]["statusCode"] is None, "Device lifecycle or load test")
    audition = read("play49", folder + "audition")
    check(audition["passed"] and audition["gui"] == stamp["binary"] and audition["gapNs"] >= 40_000_000_000
          and audition["silence"]["consumedFrames"] == 14400, "Fixed content audition")


def functional():
    old = prior.release()
    old_archive = prior.speech(old)
    prior.interactions(old)
    prior.sound(old)
    prior.blind(old_archive)
    stamp = prior.release(BASE, "main115", "ver115")
    archive = prior.speech(stamp, BASE, "signed115/")
    check(archive == old_archive, "TTS archive changed")
    prior.interactions(stamp, "main115", "signed115/", "115/")
    prior.sound(stamp, "signed115/")
    compare_archives()
    distribution(stamp)
    authors(stamp, archive)
    stopped(stamp)
    return stamp, archive


def main():
    stamp, archive = functional()
    regression(stamp)
    comparisons(stamp)
    print(json.dumps(dict(build=stamp["version"], tts=archive, checked=len(RECORDS), reports=RECORDS), indent=2))


if __name__ == "__main__":
    main()
