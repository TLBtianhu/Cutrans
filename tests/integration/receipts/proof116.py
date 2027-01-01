"""Validate the retained 0.49 trials on the machine that issued the builds."""
import json
import subprocess
import sys

import proof114
import proof115
from proof114 import ROOT, RECORDS, check, digest, read


BASE = ROOT / "out/releases/Cutrans 0.49 · 构建 116"
PREVIOUS = ROOT / "out/releases/Cutrans 0.48 · 构建 113"


def packages(stamp):
    clean = read("main116", "standalone")
    for k in ("archive", "version", "inputs", "source_tree", "binary", "headless", "compiler", "runtime", "app"):
        check(stamp[k] == clean[k], f"Independent rebuild differs in {k}")
    for name in ("Plugins", "Packages", "插件仓库"):
        def inventory(root):
            folder = root / name
            return {str(p.relative_to(folder)): digest(p) for p in folder.rglob("*") if p.is_file()}
        now, before = inventory(BASE), inventory(proof115.BASE)
        if name == "Plugins":
            # The source receipt includes SDK guide hashes and the new build number.
            def sources(root):
                return json.loads((root / name / "sources.json").read_bytes())
            a, b = sources(BASE), sources(proof115.BASE)
            check(a.keys() == b.keys() and all(k.endswith(".md") for k in a if a[k] != b[k]),
                  "Non-documentation author inputs changed")
            del now["sources.json"], before["sources.json"]
        check(now and now == before, name)
    repository = read("ver116", "repository")
    check(repository["installed"] == 124 and repository["verifiedAllReceipts"]
          and repository["checks"] >= 189 and repository["resumedObjects"] > 0, "Incomplete transfer test")
    install = read("ver116", "download/results")
    check(install["desktop"] == stamp["binary"] and install["steps"]["factory"]["packages"] == 124,
          "Desktop installation")
    check(read("main116", "offline")["missingEmbeddedRejected"], "Wrong compiler accepted")
    binding = read("type49", "signed116/typed-calls")
    check(binding["host"] == stamp["headless"] and all(binding[k]["comparison"]["sameExceptLiteralOffsets"]
          for k in ("dynamic", "linked")), "Binding changed")
    replace = read("main116", "backend-replace")
    check(replace["host"] == stamp["headless"] and replace["desktop"] == stamp["binary"], "Replace")
    prep = read("main116", "preparation")
    check(prep["host"] == stamp["headless"] and prep["pressureCancelled"], "Prepare")


def functional():
    earlier, tts = proof115.functional()
    proof115.regression(earlier)
    proof115.comparisons(earlier)
    stamp = proof114.release(BASE, "main116", "ver116")
    check(proof114.speech(stamp, BASE, "signed116/") == tts, "Different synthesis client")
    proof114.interactions(stamp, "main116", "signed116/", "116/")
    proof114.sound(stamp, "signed116/")
    proof115.authors(stamp, tts, base=BASE, task="authors116", baseline=("authors115", "result"))
    stop = read("play49", "signed116/functional/cancel-instance")
    check(stop["host"] == stamp["headless"] and stop["package"] ==
          read("play49", "signed114/cancel/cancel-instance")["package"]
          and all(row["passed"] for row in stop["trials"].values()), "Cancellation")
    packages(stamp)
    proof115.regression(stamp, BASE, "regression116")
    return stamp, tts


def performance(stamp):
    proof115.comparisons(stamp, BASE, "signed116/timing/")
    old = json.loads((PREVIOUS / "frozen.json").read_bytes())
    calls = read("type49", "signed116/call-scope")
    check(len(calls["log"]) == 9 and set(calls["metrics"]) == {"baseline", "manual", "typed"},
          "Missing binding conditions")
    for row in calls["log"]:
        expected = old if row["mode"] == "baseline" else stamp
        check(row["executable"] == expected["headless"] and row["version"] == expected["version"]
              and row["creates"] == row["destroys"] == 1 and not row["leases"]
              and row["hits"] == 78641, "Incorrect instance cost comparison")
    for group in calls["metrics"].values():
        check(all(group[k]["n"] == 903 for k in ("1", "128", "rebind", "extraBinding")), "Call counts")
    pools = read("meter49", "116/resource-queries")
    check(len(pools["trials"]) == 72 and pools["inputs"]["baseline"]["source"] ==
          pools["inputs"]["current"]["source"], "Different resource probe")
    for case, row in pools["inputs"].items():
        expected = old if case == "baseline" else stamp
        check(row["host"] == expected["headless"], "Resource binary")
    paired = read("speech49", "signed116/voice-paired")
    reverse = read("speech49", "signed116/voice-first-reverse")
    check(reverse["order"] == [[job, who] for job in ("synthesize", "recognize")
                                for who in ("current", "baseline")], "Incorrect repeat order")
    check(set(paired["runs"]) == {"baseline", "current"}, "Missing speech comparison")
    for case, data in paired["runs"].items():
        expected = old if case == "baseline" else stamp
        other = reverse["runs"][case]
        check(other["host"] == expected["headless"] and other["models"] == data["models"]
              and len(other["rows"]) == 2, "Different first-use inputs")
        check(data["host"] == expected["headless"] and data["sdk"] == expected["archive"]
              and len(data["rows"]) == 20, "Incorrect voice comparison inputs")
        for job in ("synthesize", "recognize"):
            results = {r["output"] for run in paired["runs"].values() for r in run["rows"] if r["job"] == job}
            check(len(results) == 1 and [r["output"] for r in other["rows"] if r["job"] == job] == list(results), job)
            for mode in ("reuse", "rebuild"):
                sample = [r for r in data["rows"] if r["round"] and r["job"] == job and r["mode"] == mode]
                check(len(sample) == 4 and all(r["jobMs"] >= r["readyMs"] > 0 for r in sample), job)
    menus = read("query49", "choices-10000")
    for kind in ("local", "member"):
        values = menus["measurements"][kind]
        check(set(values) == {BASE.name, PREVIOUS.name} and all(len(row["samples"]) == 16 for row in values.values()),
              "Incomplete menu measurements")


def main():
    stamp, tts = functional()
    performance(stamp)
    for args in (("tools/release/build_release.py", "--check"), ("tests/release_layout.py", "--compare-sources"),
                 ("tests/tooling/source_layout.py",)):
        subprocess.run([sys.executable, "-B", *args], cwd=ROOT, check=True)
    print(json.dumps(dict(build=stamp["version"], tts=tts, checked=len(RECORDS), reports=RECORDS), indent=2))


if __name__ == "__main__":
    main()
