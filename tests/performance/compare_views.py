"""Run after other tests have stopped. Read only two sealed releases.

python3 -B tests/performance/compare_views.py "out/Cutrans 0.42 · 构建 102" "$d"
"""
import argparse
import copy
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys

from view_files import PAIRS, summarize

ROOT = Path(__file__).resolve().parents[2]
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])


def read(name):
    return json.loads((PROOF / (name + ".json")).read_bytes())


def save(name, data):
    (PROOF / (name + ".json")).write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def measure(script, release, *flags):
    subprocess.run([sys.executable, "-B", ROOT / "tests" / script, "--release", release, *flags],
                   check=True, cwd=ROOT, stdout=subprocess.DEVNULL)


def compare(key, old, new):
    if old[key] != new[key]:
        raise AssertionError((key, old[key], new[key]))


def check_directory(reference, trial):
    compare("data", reference, trial)
    for surface in ("mcp", "desktop"):
        row = trial[surface]
        for key in ("pixels", "targets", "sha256", "revision", "rgbaSha256"):
            compare(key, reference[surface], row)
        assert row["targets"] == row["selected"]["rows"] == 12288
        assert row["all"]["pages"] == row["selected"]["pages"] == 48
        assert row["plot"]
    assert trial["query"]["cursorReplay"] and trial["query"]["rejections"] == 11


def directory_summary(rows):
    # Per-release identity, charges and response sizes are from the first
    # trial. For timings report the median of the three independent summaries.
    result = copy.deepcopy(rows[0])
    def aggregate(target, observations):
        for metric in ("medianMs", "p95Ms", "minMs", "maxMs"):
            target[metric] = statistics.median(row[metric] for row in observations)

    aggregate(result["observe"], [row["observe"] for row in rows])
    for surface in ("mcp", "desktop"):
        for key, case in result[surface].items():
            if isinstance(case, dict) and "medianMs" in case:
                aggregate(case, [row[surface][key] for row in rows])
    return result


def run(before, after, after_height):
    # Each invocation starts a new user. Finish the first type of benchmark
    # before timing the second so that no GUI or cold startup overlaps it.
    samples = [("before", before), ("after", after)]
    frozen = {k: json.loads((p / "frozen.json").read_bytes()) for k, p in samples}
    assert frozen["before"]["version"] == "Cutrans 0.42.0 (102)"
    assert frozen["after"]["version"] == "Cutrans 0.43.0 (103)"
    order = [samples if i % 2 == 0 else samples[::-1] for i in range(PAIRS)]
    rounds = {"before": [], "after": []}
    for i, pair in enumerate(order):
        for name, release in pair:
            measure("performance/view_state.py", release)
            trial = read("states")
            assert trial["host"] == frozen[name]["headless"] and trial["editor"] == "ct.edit.editor"
            assert len(trial["retainedTargets"]) == 3
            (PROOF / "states.json").replace(PROOF / f"{name}-{i}.json")
            if rounds["before"]:
                for key in ("contents", "pixels", "scope", "rounds", "warmup", "revision"):
                    compare(key, rounds["before"][0], trial)
            if rounds[name]:
                for key in ("host", "version", "packages", "editor"):
                    compare(key, rounds[name][0], trial)
            rounds[name].append(trial)
            print(trial["version"], i, trial["results"]["two_down_two_sync_back"], flush=True)
    baseline, current = (rows[0] for rows in rounds.values())
    summary = {}
    for key in baseline["results"]:
        summary[key] = {}
        for metric in ("median_ms", "p95_ms"):
            times = [statistics.median(row["results"][key][metric] for row in batch)
                     for batch in rounds.values()]
            summary[key][metric] = dict(before=times[0], after=times[1],
                                        deltaPct=round((times[1]/times[0]-1)*100, 2))
    directories = {"before": [], "after": []}
    for i, pair in enumerate(order):
        for name, release in pair:
            label = f"directory-{name}-{i}"
            height = 770 if name == "before" else after_height
            measure("system/delivery/target_pages.py", release, "--label", label, "--window-height", str(height))
            trial = read(label)
            compare("host", rounds[name][i], trial)
            assert trial["editor"] == "ct.subtitle.editor/main"
            assert trial["desktopHost"] == frozen[name]["binary"]
            if directories[name]:
                for key in ("desktopHost", "packages"):
                    compare(key, directories[name][0], trial)
            directories[name].append(trial)
            check_directory(directories["before"][0], trial)
            print(name, i, trial["desktop"]["pixels"], trial["desktop"]["all"], flush=True)
    file_runs = {"before": [], "after": []}
    for i, pair in enumerate(order):
        for name, release in pair:
            measure("performance/view_files.py", release, "--trial", str(i))
            trial = read("viewfiles")
            for key in ("contents", "revision", "host", "packages", "version"):
                compare(key, rounds[name][i], trial)
            file_runs[name].append(trial)
            compare("initialView", file_runs["before"][0], trial)
            compare("logicalView", file_runs["before"][0], trial)
    files = {}
    for name, runs in file_runs.items():
        full = summarize(runs)
        save("viewfiles" if name == "after" else "viewfiles-before", full)
        files[name] = {k: v for k, v in full.items() if k != "trials"}
    for key in ("initialView", "logicalView"):
        compare(key, read("viewfiles-before"), read("viewfiles"))
    report = dict(before=baseline["version"], after=current["version"], pairs=PAIRS,
                  order=[[name for name, _ in pair] for pair in order], trials=current["rounds"],
                  warmup=current["warmup"], scope=current["scope"], pixels=current["pixels"],
                  contents=current["contents"], revision=current["revision"], results=summary,
                  retainedTargets=current["retainedTargets"],
                  directory={name: directory_summary(batch) for name, batch in directories.items()},
                  viewfiles=files)
    save("comparison", report)
    print("Verified both input and output identities", PROOF / "comparison.json")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument("--after-height", type=int, default=770,
                        help="Adjust the new logical window height to match the old canvas pixels")
    args = parser.parse_args()
    run(args.before.resolve(), args.after.resolve(), args.after_height)
