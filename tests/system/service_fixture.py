"""Install explicit services and the requested factory dependency trees for each test."""
import json
import os
from pathlib import Path

_prepared = {}


def install_packages(client, folder, *names):
    """Follow only requires. Tests that exercise a particular editor name it explicitly."""
    installed = set()

    def add(name):
        if name in installed:
            return
        path = folder / (name + ".cti")
        spec = json.loads(json.loads(path.read_bytes())["manifest"])
        assert spec["name"] == name, path
        for dep in spec.get("requires", []):
            add(dep)
        result = client.call("install", path=str(path.resolve()))
        assert result["name"] == name, result
        installed.add(name)

    for name in names:
        add(name)
    return installed


def prepare_services(host, home, *, runtime=None, env=None, services=None):
    """Explicit setup before the first launch. Reopens must reuse the existing installation."""
    from client import install_services

    profile = Path(home).resolve()
    scratch = Path(os.environ["CUTRANS_SCRATCH_DIR"]).resolve()
    if not profile.is_relative_to(scratch):
        raise ValueError(f"测试配置必须在任务的临时目录内 {profile}")
    context = dict(os.environ if env is None else env)
    if env is None:
        context.update(HOME=str(scratch), CFFIXED_USER_HOME=str(scratch), TMPDIR=str(scratch) + "/")
    if runtime:
        context["CUTRANS_RUNTIME"] = str(Path(runtime).resolve())
    root = Path(host).resolve().parents[3]
    folder = Path(os.environ.get("CUTRANS_SERVICES", root / "Plugins"))
    if not (folder / "index.json").is_file():
        raise ValueError(f"缺少独立服务包目录 {folder}，请设置 CUTRANS_SERVICES")
    key = (profile, folder, tuple(sorted(services)) if isinstance(services, (list, set)) else services)
    if key not in _prepared or not (profile / "Packages").is_dir():
        _prepared[key] = set(install_services(host, profile, folder, env=context, services=services))
    return _prepared[key]


def only_services(client):
    """Verify an otherwise empty profile after the explicit service installation."""
    profile = Path(client.env["CUTRANS_HOME"]).resolve()
    expected = {name for (root, _, _), names in _prepared.items() if profile == root for name in names}
    actual = client.call("plugins")["plugins"]
    return bool(expected) and len(actual) == len(expected) and {p["name"] for p in actual} == expected
