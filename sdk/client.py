"""Cutrans 0.49 synchronous MCP stdio client. Uses only the Python standard library."""
import json
import math
import os
from pathlib import Path
import subprocess
import time


class ToolError(RuntimeError):
    """A tool rejected the request. The connection is still usable."""

    def __init__(self, payload):
        self.payload = payload
        super().__init__(f"{payload.get('err')} · {payload.get('message')}")


class Client:
    def __init__(self, executable, *, home=None, mode="auto"):
        if mode not in ("auto", "attach", "isolated"):
            raise ValueError("mode must be auto, attach or isolated")
        self.command = [os.fspath(executable), "mcp"]
        if mode != "auto":
            self.command.append("--" + mode)
        self.env = os.environ.copy()
        if home is not None:
            self.env["CUTRANS_HOME"] = str(Path(home).expanduser().resolve())
        self.process = None

    def __enter__(self):
        if self.process is not None:
            raise RuntimeError("Client already connected")
        self.process = subprocess.Popen(self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        encoding="utf-8", env=self.env)
        self.serial = 0
        try:
            self.server = self.request("initialize", protocolVersion="2025-11-25", capabilities={},
                                       clientInfo={"name": "cutrans-python", "version": "0.49.0"})
            self._send({"method": "notifications/initialized"})
            return self
        except BaseException:
            self.close()
            raise

    def close(self):
        proc, self.process = self.process, None
        if proc is None:
            return
        try:
            proc.stdin.close()
        except BrokenPipeError:
            pass
        proc.stdout.close()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()

    def __exit__(self, exc_type, exc, tb):
        self.close()

    def _send(self, message):
        if self.process is None:
            raise RuntimeError("Use 'with Client(...) as c:' to open a connection")
        line = json.dumps(dict(message, jsonrpc="2.0"), ensure_ascii=False, allow_nan=False)
        self.process.stdin.write(line + "\n")
        self.process.stdin.flush()

    def request(self, method, **params):
        """Return an MCP result, with all content blocks intact."""
        self.serial += 1
        self._send(dict(id=self.serial, method=method, params=params))
        line = self.process.stdout.readline()
        if not line:
            raise ConnectionError("Cutrans MCP connection closed. Check stderr and CUTRANS_HOME.")
        reply = json.loads(line)
        if reply.get("jsonrpc") != "2.0" or reply.get("id") != self.serial:
            raise RuntimeError("Unexpected MCP response")
        if "error" in reply:
            raise RuntimeError(reply["error"])
        return reply["result"]

    def tools(self):
        return self.request("tools/list")["tools"]

    def call(self, op, **args):
        """Return the operation dictionary. image/audio are base64 PNG/WAV strings."""
        result = self.request("tools/call", name=op, arguments=args)
        body = {}
        for block in result["content"]:
            kind = block["type"]
            if kind == "text":
                body.update(json.loads(block["text"]))
        if result.get("isError"):
            raise ToolError(body)
        for block in result["content"]:
            kind = block["type"]
            if kind not in ("image", "audio"):
                continue
            # Each image or audio belongs to one explicitly declared result.
            # Read all metadata first since text can follow the media blocks.
            path = block.get("_meta", {}).get("cutrans.path")
            if not isinstance(path, list) or not all(isinstance(key, str) for key in path):
                raise ValueError("Missing or invalid media path")
            owner = body
            for key in path:
                if not isinstance(owner, dict) or key not in owner:
                    raise ValueError("Missing media owner")
                owner = owner[key]
            if not isinstance(owner, dict) or kind in owner:
                raise ValueError("Invalid or duplicate media field")
            owner[kind] = block["data"]
        return body

    def wait_view_ready(self, *, space, observer, viewId, timeout=5.0):
        """Poll a named view without attaching or replaying writes. Timeout is in seconds."""
        if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout < 0:
            raise ValueError("timeout must be finite and nonnegative")
        deadline = time.monotonic() + timeout
        while True:
            views = self.call("view.list", space=space, observer=observer, viewId=viewId)["views"]
            if not views:
                raise LookupError(f"MissingView · {observer}/{viewId}")
            if views[0]["ready"]:
                return views[0]
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"{observer}/{viewId} · {views[0]['busy']}")
            time.sleep(min(remaining, 0.02))


def install_services(host, home, folder, *, env=None, services=None):
    """Explicitly install CTI services and their dependencies into one profile.

    The catalogue is a local directory with index.json and <package>.cti.
    Supply one service name, a collection, or None for all advertised services.
    Explicit requests select packages from the catalogue. For each service
    these packages use, reuse the selected provider or install the catalogue
    preset. Client never invokes this helper implicitly. Run before connecting.
    """
    import base64
    from hashlib import sha256
    import re

    def require(condition, reason):
        if not condition:
            raise ValueError(reason)

    def unique(items):
        obj = {}
        for key, value in items:
            require(key not in obj, f"重复的 JSON 键 {key}")
            obj[key] = value
        return obj

    chosen = None if services is None else ({services} if isinstance(services, str) else set(services))
    if chosen == set():
        return []
    folder = Path(folder).resolve()
    index = json.loads((folder / "index.json").read_bytes(), object_pairs_hook=unique)
    require(isinstance(index, dict), "缺少服务索引")
    providers = {}
    for name, info in index.items():
        require(isinstance(info, dict) and isinstance(info.get("services"), list),
                f"{name} 缺少服务声明")
        for service in info["services"]:
            require(isinstance(service, str) and service, f"{name} 服务声明无效")
            providers.setdefault(service, []).append(name)
    if chosen is None:
        chosen = set(providers)
    if not chosen:
        return []
    require(chosen <= providers.keys(), f"未找到服务 {sorted(chosen - providers.keys())}")
    roots = [name for name, info in index.items() if chosen.intersection(info["services"])]
    program = [str(Path(host).resolve()), "run", "--isolated"]
    profile = Path(home).expanduser().resolve()
    client_env = dict(os.environ if env is None else env, CUTRANS_HOME=str(profile))
    identifier = re.compile(r"[A-Za-z][A-Za-z0-9._-]{0,179}")
    try:
        pins = json.loads(client_env.get("CUTRANS_PROVIDERS", "{}"), object_pairs_hook=unique)
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError("InvalidProviders · CUTRANS_PROVIDERS") from exc
    require(isinstance(pins, dict) and all(
        identifier.fullmatch(key) and isinstance(value, str) and identifier.fullmatch(value)
        for key, value in pins.items()), "InvalidProviders · CUTRANS_PROVIDERS")

    def invoke(commands):
        result = subprocess.run(program, env=client_env, text=True, capture_output=True, timeout=120,
                                input="".join(json.dumps(c) + "\n" for c in commands))
        require(result.returncode == 0, f"启动宿主失败 {result.stderr[-1000:]}")
        lines = result.stdout.splitlines()
        require(len(lines) == len(commands), f"安装回执不完整 {result.stderr[-1000:]}")
        return [json.loads(line) for line in lines]

    # A fresh profile needs no probe. Existing profiles must resolve through
    # the same registry as the desktop, including disabled or broken providers.
    listing = dict(op="service.list", args={})
    installed = []
    if profile.exists():
        before, = invoke([listing])
        require(isinstance(before.get("providers"), list), f"无法读取服务表 {str(before)[:500]}")
        installed = before["providers"]
    selected = {row["service"] for row in installed if row["selected"]}
    disabled = {row["name"] for row in installed if not row["enabled"]}
    ordered, active = {}, set()

    def fulfill(name, service, preset):
        if service in selected:
            return
        explicit = pins.get(service)
        offers = providers.get(service, [])
        # A supplied package can provide several services. Never silently
        # pull an unrelated provider based only on the order of the index.
        target = explicit if explicit is not None else next(
            (p for p in sorted(offers) if p in roots or p in ordered), preset.get(service))
        path = f"{name} → {service}" + (f" → {target}" if target is not None else "")
        require(target not in disabled, f"PluginDisabled · {path}")
        require(target in offers, f"MissingService · {path}")
        add(target)

    def add(name):
        require(name in index and identifier.fullmatch(name),
                f"索引引用了未知包 {name}")
        require(name not in active, f"循环依赖 {name}")
        if name in ordered:
            return
        active.add(name)
        file = folder / (name + ".cti")
        require(file.resolve() == file, f"{name} 归档不在目录内")
        data = file.read_bytes()
        archive = json.loads(data, object_pairs_hook=unique)
        require(set(archive) == {"manifest", "bitcode", "sha256"}, f"{name} 包结构无效")
        text = archive["manifest"]
        spec = json.loads(text, object_pairs_hook=unique)
        require(spec["name"] == name and type(spec.get("abi")) is int and spec["abi"] == 49,
                f"{name} 包名或 ABI 不符")
        bitcode = base64.b64decode(archive["bitcode"], validate=True)
        require(sha256(text.encode() + b"\0" + bitcode).hexdigest() == archive["sha256"],
                f"{name} 包内摘要不一致")
        uses = spec.get("uses", [])
        preset = index[name].get("installWith")
        require(isinstance(preset, dict) and all(k in uses and isinstance(v, str) and v
                for k, v in preset.items()), f"{name} 安装预设与服务需求不符")
        # A client may drive a translated host. Only the native reader can
        # confirm the actual target. Never load a compiler on the client.
        target = index[name].get("target")
        require(target in ("portable64", "aarch64-macos", "aarch64-linux-gnu",
                           "x86_64-linux-gnu", "x86_64-windows-msvc") if bitcode else target == "any",
                f"{name} 目标与位码类型不符")
        expected = dict(sha256=sha256(data).hexdigest(), title=spec["title"], uses=uses, installWith=preset, target=target,
                        requires=spec.get("requires", []), projection=spec.get("projection"),
                        llvmBytes=len(bitcode), services=spec.get("services", []),
                        editors={k: ed["target"] for k, ed in spec.get("editors", {}).items()})
        require(expected == index[name], f"{name} 声明或摘要与索引不符")
        for dep in spec.get("requires", []):
            add(dep)
        for service in uses:
            fulfill(name, service, preset)
        active.remove(name)
        ordered[name] = spec

    for name in roots:
        require(name not in disabled, f"PluginDisabled · {name}")
        add(name)
    commands = [dict(op="install", args={"path": str(folder / (name + ".cti"))}) for name in ordered]
    replies = invoke([*commands, listing])
    for (name, spec), reply in zip(ordered.items(), replies):
        require(reply == spec, f"{name} 安装失败或回执不符 {str(reply)[:500]}")
    visible = {(r["name"], r["service"]) for r in replies[-1].get("services", [])}
    for name in roots:
        for service in index[name]["services"]:
            why = next((row for row in replies[-1].get("providers", [])
                        if row["name"] == name and row["service"] == service), None)
            require((name, service) in visible, f"服务不可用 {name} → {service} · {why}")
    return list(ordered)
