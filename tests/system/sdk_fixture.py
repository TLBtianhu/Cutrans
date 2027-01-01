"""Build a test author's SDK from the checkout or copy an explicit delivery verbatim."""
from pathlib import Path
import json
import re
import shutil
import sys

ROOT = Path(__file__).resolve().parents[2]
CHECKOUT = ROOT / "sdk"


def editor_manifest(sdk, name):
    """Fetch an editor by package name, independent of the order of examples."""
    source = (sdk / "docs/Editor.md").read_text()
    blocks = re.findall(r"```json\n(.*?)```", source, re.S)
    result, = [text for text in blocks if json.loads(text).get("name") == name]
    return result


def dependency(sdk, name):
    """Only source-tree tests address factory inputs directly."""
    if sdk.resolve() == CHECKOUT:
        return ROOT / "plugins/src" / name
    return sdk / "deps" / name


def sdk_libraries(modules, name):
    """Let the SDK validate the entire dependency tree in the isolated author's copy."""
    libraries = {}

    def visit(key):
        manifest = json.loads((modules[key] / "plugin.json").read_bytes())
        for dep in manifest.get("requires", []):
            if dep not in libraries:
                libraries[dep] = modules[dep]
                visit(dep)

    visit(name)
    return [arg for path in libraries.values() for arg in ("--lib", path)]


def timed_dial(sdk, work):
    """A test-only timed variant of the static public dial, for playback and transport."""
    folder = shutil.copytree(sdk / "example/demo.dial", work / "demo.dial")
    manifest = folder / "plugin.json"
    doc = json.loads(manifest.read_bytes())
    doc["formats"]["demo.level"]["request"]["fields"]["t"] = dict(type="number", default=0)
    manifest.write_text(json.dumps(doc, ensure_ascii=False))
    return folder


def copy_sdk(source, destination):
    # An explicitly supplied SDK must work in isolation. Never fill a missing
    # dependency from the checkout when testing a published archive.
    if source.resolve() != CHECKOUT:
        return shutil.copytree(source, destination)
    sys.path.insert(0, str(ROOT / "tools"))
    from freeze import sdk_sources

    destination.mkdir(parents=True)
    for relative, path in sdk_sources().items():
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
    return destination
