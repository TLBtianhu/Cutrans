"""Validate both publication modes and the identity locator using only the SDK."""
import json
import os
from pathlib import Path
import tempfile

from test_author import blocks, pack, package, simulate


def check(work):
    examples = {p["name"]: p for p in map(json.loads, blocks("Projection.md", "json")) if "name" in p}
    fmt, local, relay = (examples[k] for k in ("lab.measure", "lab.instrument", "lab.calibrate"))

    def validate(*packages, error=None):
        try:
            missing = pack.validate_manifests([dict(manifest=m, code="schema" in m) for m in packages])
        except ValueError as exc:
            if not error or error not in str(exc) or "lab.calibrate" not in str(exc) or "publish" not in str(exc):
                raise
            return
        if error or missing:
            raise AssertionError((error, missing, packages))

    validate(fmt, local, relay)
    field = relay["schema"]["fields"]["input"]
    for spec in (dict(field, required=False), dict(field, format=["lab.measure"]),
                 dict(field, format="another.format"), {"type": "integer"}):
        bad = dict(relay, schema=dict(type="object", fields=dict(input=spec)))
        validate(bad, error="InvalidPublish")
    for mapping in (dict(source="input"), dict(source="/missing"), dict(source="/input/nested"),
                    dict(source="/input", path="/input"), dict(source="/input", parent="group"),
                    dict(source="/input", fields={})):
        validate(fmt, dict(relay, publish=dict(stations=mapping)), error="InvalidPublish")
    validate(fmt, dict(relay, publish=dict(other=dict(source="/input"))), error="CollectionMismatch")
    validate(fmt, dict(relay, publish={}), error="CollectionMismatch")

    # Change only the format's public directory, not the relay declaration.
    # Both references carry the same id, but only /input forwards stations.
    stations = fmt["formats"]["lab.measure"]["collections"]["stations"]
    stations.update(hierarchy=True, fields=dict(height=dict(type="number")))
    field["locate"] = "identity"
    relay["schema"]["fields"]["other"] = field
    validate(relay, fmt)
    provider = work / fmt["name"]
    provider.mkdir()
    (provider / "plugin.json").write_text(json.dumps(fmt), encoding="utf-8")
    folder = package(work, relay, """
const ct = @import("cutrans");
export fn ct_render(raw: *ct.CT, _: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    return c.object();
}""")
    catalog = {"stations": [
        {"$id": "b", "name": "北", "height": 7.5, "parent": "a"},
        {"$id": "a", "name": "南", "height": 9, "parent": ""},
    ]}
    args = ["--lib", provider, "--values", '{"input":8,"other":8}', "--catalog", "8=" + json.dumps(catalog)]
    reply = simulate(folder, *args)
    assert reply["catalog"] == catalog and not reply.get("reads")
    hit = dict(position={"column": 3}, member=dict(collection="stations", key="b"))
    for reverse in (False, True):
        request = json.dumps(dict(hit, reverse=reverse))
        for path in ("/input", "/other"):
            answer = simulate(folder, *args, "--locate", path, "--request", request)
            expected = hit if path == "/input" else dict(position=hit["position"])
            assert answer["result"]["positions"] == [expected], answer
    return dict(rejected=12, forwarded=reply["catalog"], locations=4)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.getenv("CUTRANS_SCRATCH_DIR")) as tmp:
        print(json.dumps(check(Path(tmp)), ensure_ascii=False))
