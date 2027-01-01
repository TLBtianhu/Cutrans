"""Run the extracted pair on a clean machine with just a headless binary."""
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def requests(folder):
    # A fresh isolated process allocates s1 for the first blank workspace.
    commands = [
        ("install", dict(path=str(folder / "ember.xcorr.cti"))),
        ("install", dict(path=str(folder / "ember.align.cti"))),
        ("blank", {}),
        ("create", dict(space="s1", plugin="ember.align")),
        ("observe", dict(space="s1", id=1)),
        ("patch", dict(space="s1", id=1, revision=1,
                       patches=[dict(op="replace", path="/swap", value=True)])),
        ("observe", dict(space="s1", id=1)),
        ("undo", dict(space="s1", revision=2)),
        ("observe", dict(space="s1", id=1)),
    ]
    return "".join(json.dumps(dict(op=op, args=args)) + "\n" for op, args in commands)


def check(host, folder, home):
    raw = subprocess.check_output([host, "run", "--isolated"], input=requests(folder), text=True,
                                  env=dict(os.environ, CUTRANS_HOME=str(home)))
    rows = [json.loads(line) for line in raw.splitlines()]
    assert len(rows) == 9 and all("err" not in row for row in rows), rows
    observations = rows[4::2]
    for rev, (row, lag) in enumerate(zip(observations, [2, -2, 2]), 1):
        value = row["value"]
        assert row["revision"] == rev and value["valid"] and value["inverted"], row
        assert value["lag"] == lag and abs(value["coefficient"] + 1) < 1e-12, row
        assert math.isclose(value["microseconds"], lag * 1e6 / 48000, rel_tol=1e-12)
    assert observations[0]["value"] == observations[2]["value"]
    return observations


if __name__ == "__main__":
    host, folder = map(lambda arg: Path(arg).resolve(), sys.argv[1:])
    with tempfile.TemporaryDirectory(dir=os.environ.get("CUTRANS_SCRATCH_DIR")) as tmp:
        print(json.dumps(check(host, folder, Path(tmp) / "home"), indent=2))
