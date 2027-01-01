"""Compile both halves of the public pool example without private headers."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

SDK = Path(__file__).resolve().parents[1]


def check(work):
    sections = (SDK / "docs/Instances.md").read_text().split("## 提供自己的池")[1]
    code = [part.split("\n```")[0] for part in sections.split("```zig\n")[1:]]
    assert len(code) == 2
    service = dict(name="demo.pages", title="工作页", abi=46)
    consumer = dict(name="demo.bins", title="bins", abi=46, requires=["demo.pages"], link=["demo.pages"],
                    formats={"demo.value": dict(present="value", request=dict(type="object", fields={"t":dict(type="number",default=0)}))},
                    projection="demo.value", schema=dict(type="object", fields={}))
    for manifest, source in zip((service, consumer), code):
        folder = work / manifest["name"]
        folder.mkdir()
        (folder / "plugin.json").write_text(json.dumps(manifest))
        (folder / "plugin.zig").write_text(source)
        libs = ["--lib", work / "demo.pages"] if manifest == consumer else []
        subprocess.run([sys.executable, "-B", SDK / "pack.py", folder, work / (folder.name + ".cti"),
                        *libs], cwd=work, check=True, stdout=subprocess.DEVNULL)

    def run(limit):
        result = json.loads(subprocess.check_output(
            [sys.executable, "-B", SDK / "mock.py", folder, *libs, "--memory-budget", str(limit),
             "--warmup", '{}', "--warmup", '{"t":2}'], cwd=work))
        assert result["result"] == {"value": 144} and not any(result["memory"]["current"].values()), result
        return result

    pooled = run(1 << 20)
    assert pooled["instances"] == dict(creates=1, hits=2, destroys=1), pooled
    assert pooled["memory"]["peak"]["retainedBytes"] == 65536 + 16, pooled
    private = run(0)
    assert private["memory"]["peak"]["managedBytes"] == 512 and not private["instances"]["creates"], private
    results = dict(pooled=pooled, temporary=private)
    for label, arg, value in (("void", "void", "{}"), ("empty", "NoArgs", ".{}")):
        source = (code[0].replace("size: usize) !Page", "_: " + arg + ") !Page")
                  .replace("alloc(u8, size)", "alloc(u8, 65536)")
                  .replace("Pool(Page, usize)", "Pool(Page, " + arg + ")")
                  .replace("}, size) orelse", "}, " + value + ") orelse"))
        if label == "empty":
            source = "const NoArgs = struct {};\n" + source
        assert "Pool(Page, " + arg + ")" in source
        (work / "demo.pages" / "plugin.zig").write_text(source)
        results[label] = run(1 << 20)
        assert results[label]["instances"] == pooled["instances"]
        assert results[label]["memory"] == pooled["memory"]
    return results


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.getenv("CUTRANS_SCRATCH_DIR")) as tmp:
        print(json.dumps(check(Path(tmp))))
