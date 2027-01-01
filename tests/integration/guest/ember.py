#!/usr/bin/env python3
"""Run the independent author's unmodified two-package delivery inside Linux."""
import base64
import hashlib
import json
import math
from pathlib import Path
import runpy

from headless import ROOT, arguments, run_pair
from run import digest

TOLERANCE = 1e-12


def requests(work):
    author = ROOT / "examples/zig_plugins/ember/guest.py"
    cold = runpy.run_path(str(author))["requests"](Path("/"))
    lines = cold.splitlines(keepends=True)
    if len(lines) != 9:
        raise ValueError("Expected nine commands in the author's test")
    (work / "cold.jsonl").write_text(cold)
    # Packages survive a process exit. The author's blank space is intentionally recreated.
    (work / "reopen.jsonl").write_text("".join(lines[2:]))
    return len(lines), len(lines) - 2


def correlation(x, y, lag):
    """Independent reference for the nonconstant overlapping samples in this fixture."""
    pairs = [(a, y[i + lag]) for i, a in enumerate(x) if 0 <= i + lag < len(y)]
    u, v = zip(*pairs)
    m, n = sum(u) / len(u), sum(v) / len(v)
    numerator = sum((a - m) * (b - n) for a, b in pairs)
    return numerator / math.sqrt(sum((a - m) ** 2 for a in u) * sum((b - n) ** 2 for b in v))


def check(rows, cold, replay):
    if rows[2:cold] != rows[cold:cold + replay]:
        raise RuntimeError("Fresh and cached replies differ")
    fields = rows[1]["schema"]["fields"]
    a, b = [fields[key]["default"] for key in ("a", "b")]
    readings, errors = [], []
    for index, lag, revision in [(4, 2, 1), (6, -2, 2), (8, 2, 3)]:
        row = rows[index]
        value = row["value"]
        reference = "A" if lag > 0 else "B"
        if (row["format"] != "ember.delay" or row["revision"] != revision or
                value["valid"] is not True or value["inverted"] is not True or
                value["lag"] != lag or value["reference"] != reference or
                value["radius"] != 6 or len(value["curve"]) != 13 or
                not math.isclose(value["coefficient"], -1, abs_tol=TOLERANCE, rel_tol=0) or
                not math.isclose(value["microseconds"], lag * 1e6 / 48000, abs_tol=TOLERANCE, rel_tol=0)):
            raise ValueError(f"Unexpected delay or polarity at request {index + 1}: {value}")
        x, y = (a, b) if reference == "A" else (b, a)
        for offset, actual in enumerate(value["curve"], start=-6):
            expected = correlation(x, y, offset)
            if isinstance(actual, bool) or not math.isclose(actual, expected, abs_tol=TOLERANCE, rel_tol=0):
                raise ValueError(f"Request {index + 1}, lag {offset}: {actual}, expected {expected}")
            errors.append(abs(actual - expected))
        readings.append(dict(revision=revision, lag=lag, coefficient=value["coefficient"],
                             microseconds=value["microseconds"], reference=reference))
    return dict(readings=readings, requestsPerProcess=[cold, replay, replay], tolerance=TOLERANCE,
                curveSamples=len(errors), maxCurveError=max(errors))


if __name__ == "__main__":
    parser = arguments(__doc__)
    parser.add_argument("--delivery", type=Path, required=True)
    args = parser.parse_args()
    delivery = args.delivery.resolve()

    def prepare(work, sdk, target):
        hashes = json.loads((delivery / "hashes.json").read_bytes())
        paths = []
        for name, expected in (("ember.xcorr", hashes["ember.xcorr"]),
                               ("ember.align", hashes["ember.align"][target])):
            path = delivery / target / (name + ".cti")
            bc = base64.b64decode(json.loads(path.read_bytes())["bitcode"], validate=True)
            if digest(path) != expected["cti"] or hashlib.sha256(bc).hexdigest() != expected["bitcode"]:
                raise ValueError(f"{target} {name} does not match the original delivery")
            paths.append(path)
        return paths

    run_pair(args, "ember", prepare, requests, check)
