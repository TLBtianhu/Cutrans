"""Use each release's own SDK, client, packages and binaries to time full candidate reads."""
import argparse
from contextlib import ExitStack
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns


def fixture(stack, release, count):
    root = Path(stack.enter_context(TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"])))
    sdk = release / "SDK"
    spec = importlib.util.spec_from_file_location("candidate_client", sdk / "client.py")
    api = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(api)
    host, = release.glob("*.app/Contents/MacOS/cutrans-headless")
    package = root / "bench.choices"
    package.mkdir()
    abi = json.loads((sdk / "example/demo.dial/plugin.json").read_bytes())["abi"]
    row = dict(type="object", fields=dict(title=dict(type="string"), code=dict(type="integer")))
    fields = dict(rows=dict(type="array", identity=True, items=row, label="title"),
                  input=dict(type="ref", format="bench.rows"),
                  pick=dict(type="member", source="input", collection="rows"),
                  local=dict(type="local", target="/rows"))
    manifest = dict(name=package.name, abi=abi, title="表单", schema=dict(type="object", fields=fields),
                    projection="bench.rows", publish=dict(rows=dict(path="/rows", fields=dict(code="code"))),
                    formats={"bench.rows": dict(present="value", collections=dict(
                        rows=dict(title="条目", fields=dict(code=dict(type="integer")))))})
    (package / "plugin.json").write_text(json.dumps(manifest))
    (package / "plugin.zig").write_text('const ct = @import("cutrans");\n'
                                        'export fn ct_render(_: *ct.CT, v: ct.Value) ct.Value { return v; }\n')
    archive = root / "choices.cti"
    subprocess.run([sys.executable, "-B", sdk / "pack.py", package, archive], check=True)
    home = root / "user"
    api.install_services(host, home, release / "Plugins", services=["mcp"])
    client = stack.enter_context(api.Client(host, home=home, mode="isolated"))
    client.call("install", path=str(archive))
    client.call("env.create", environment="test")
    space = client.call("open", environment="test")["space"]
    data = [{"$id": f"row{i}", "title": f"选项 {i // 2}", "code": i} for i in range(count)]
    source = client.call("create", space=space, plugin=package.name, values=dict(rows=data))["id"]
    target = client.call("create", space=space, plugin=package.name, values=dict(input=source))["id"]
    client.call("env.flush", space=space)

    def query(kind):
        before = perf_counter_ns()
        result = client.call("candidates", space=space, id=target if kind == "member" else source,
                             path="/pick" if kind == "member" else "/local")
        ms = (perf_counter_ns() - before) / 1e6
        return result["items"], ms

    return query


def measure(releases, count, rounds):
    assert count % 2 == 0 and count > 0 and rounds >= 2
    expected = [dict(value="", label="无")]
    expected.extend(dict(value=f"row{i}", label=f"选项 {i // 2} · @row{i}") for i in range(count))
    out = dict(rows=count, rounds=rounds, itemsHash=hashlib.sha256(json.dumps(expected).encode()).hexdigest(),
               unit="ms", includes="MCP stdio client round trip and full JSON decoding", measurements={})
    with ExitStack() as stack:
        tools = {r.name: fixture(stack, r, count) for r in releases}
        for kind in ("member", "local"):
            ms = {r: [] for r in tools}
            for order in range(rounds + 1):
                for name in (reversed(tools) if order % 2 else tools):
                    items, elapsed = tools[name](kind)
                    assert items == expected, (kind, name, items[:2], items[-1])
                    ms[name].append(elapsed)
            out["measurements"][kind] = {
                name: dict(first=values[0], median=statistics.median(values[1:]), samples=values[1:])
                for name, values in ms.items()}
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("release", type=Path, nargs="+")
    parser.add_argument("--count", type=int, default=10000)
    parser.add_argument("--rounds", type=int, default=16)
    args = parser.parse_args()
    report = measure([p.resolve() for p in args.release], args.count, args.rounds)
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / f"choices-{args.count}.json"
    proof.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    print(proof)
