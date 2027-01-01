#!/usr/bin/env python3
"""Install every factory package in a fresh profile and exercise MCP and NanoUI."""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))
from plugins.factory import FACTORY_COUNT
from desktop.geometry import point, surface
from frontends.install import LEFT_CANVAS
import disk

ENVIRONMENT = "出厂插件联合验收"
COMPOSITIONS = 63  # one of each kind
# Called by symbol while an action runs. Their own tests execute them.
CALLED = {"ct.listen": "music.py", "ct.singing.voice": "music.py", "ct.speech.asr": "speech.py"}
USED = 81  # transitive composition dependencies, excluding optional synthesis providers
PNG = b"\x89PNG\r\n\x1a\n"
# These six views can show only the artwork in their initial state. Their
# pixels alone cannot tell us whether editing aids respond to the theme.
ART_PREVIEWS = {f"ct.{name}.editor/main" for name in ("canvas", "picture", "puppet", "rig", "space", "vector")}


def check(ok, message):
    if not ok:
        raise AssertionError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def file_sha(path):
    return sha(path.read_bytes())


def packages(folder):
    import bundle

    index = json.loads((folder / "index.json").read_bytes())
    check(len(index) == FACTORY_COUNT and set(index) == {p.stem for p in folder.glob("*.cti")}, "出厂包清单不完整")
    specs, report = {}, {}
    for name, info in index.items():
        path = folder / (name + ".cti")
        data = path.read_bytes()
        check(sha(data) == info["sha256"], f"{name} 文件摘要不符")
        archive = json.loads(data)
        text = archive["manifest"]
        spec = json.loads(text)
        code = base64.b64decode(archive["bitcode"], validate=True)
        check(sha(text.encode() + b"\0" + code) == archive["sha256"], f"{name} 包内摘要不符")
        check(type(spec["abi"]) is int and spec["abi"] == 49 and spec["name"] == name and len(code) == info["llvmBytes"],
              f"{name} 包头错误")
        target = bundle.identify(code) if code else "any"
        check(target == info["target"] and target in {"any", "portable64", "aarch64-macos"},
              f"{name} 目标平台不符 {target}")
        for key in ("services", "uses"):
            check(spec.get(key, []) == info[key], f"{name} 的服务声明 {key} 与目录不符")
        defaults = info["installWith"]
        check("installWith" not in spec and set(defaults) <= set(info["uses"]) and
              all(service in index[provider]["services"] for service, provider in defaults.items()),
              f"{name} 安装预设与服务要求不符")
        check(spec.get("requires", []) == info["requires"] and set(info["requires"]) <= specs.keys(),
              f"{name} 依赖缺失或未排在使用者之前")
        specs[name] = spec
        report[name] = {"digest": archive["sha256"], "codeBytes": len(code), "target": target,
                        "requires": info["requires"], "uses": info["uses"], "installWith": defaults, "linkedBy": []}
    check(index["ct.gui"]["requires"] == ["ct.timeline"] and set(index["ct.gui"]["uses"]) == {"canvas", "schema"}
          and index["ct.gui"]["installWith"] == {"canvas":"ct.ui.canvas", "schema":"ct.ui.schema"},
          "官方桌面应请求两个服务，由目录在空机安装推荐实现")
    providers = {}
    for name, spec in specs.items():
        for key, editor in spec.get("editors", {}).items():
            target = editor["target"]
            check(target != name and target in spec["requires"] and "schema" not in spec,
                  f"{name}/{key} 应独立于合成并直接依赖目标 {target}")
            if "slot" in editor:
                providers.setdefault((target, editor["slot"]), []).append(f"{name}/{key}")
    for name, spec in specs.items():
        for dep in spec.get("link", []):
            check(dep in report[name]["requires"] and report[dep]["codeBytes"], f"{name} 未声明可链接的 {dep}")
            report[dep]["linkedBy"].append(name)
        if "schema" in spec:
            report[name]["layout"] = layout(spec, providers)
    return specs, report


def layout(spec, providers):
    """Exercise the factory UX contract in addition to SDK schema validation."""
    name = spec["name"]
    check("ui" in spec, f"{name} 缺少出厂布局")

    def walk(node):
        yield node
        for child in node.get("children", []):
            yield from walk(child)

    nodes = list(walk(spec["ui"]))
    actions = [node["name"] for node in nodes if node["kind"] == "action"]
    check(sorted(actions) == sorted(spec.get("actions", {})), f"{name} 动作入口不完整或重复")
    for node in nodes:
        if node["kind"] == "action" and spec["actions"][node["name"]]["args"]["fields"]:
            check("args" not in node, f"{name} 的 {node['name']} 应先打开参数表单")
    paths = [node["path"] for node in nodes if node["kind"] in ("list", "field")]
    check(len(paths) == len(set(paths)), f"{name} 布局重复显示字段")

    def bindings(field, prefix=""):
        if field["type"] == "object":
            for key, child in field["fields"].items():
                yield from bindings(child, prefix + "/" + key)
        else:
            yield prefix
            if field.get("identity"):
                yield from bindings(field["items"], prefix + "/@")

    # Only actions should replace these stored comparison values from the
    # working panel. The full inspector can still display every logical field.
    snapshots = {
        "ct.wavefx": {"/accepted/" + key for key in ("lowDb", "midDb", "highDb", "width")},
        "ct.subtitle": {"/suggestions/@/" + key for key in ("cue", "text", "oldStart", "oldEnd")},
    }
    expected = set(bindings(spec["schema"])) - snapshots.get(name, set())
    check(expected == set(paths), f"{name} 出厂布局与可编辑字段差异 {sorted(set(paths) ^ expected)}")
    lists = {node["path"] for node in nodes if node["kind"] == "list"}
    for path in paths:
        parts = path.split("/")
        for i, token in enumerate(parts):
            if token == "@":
                parent = "/".join(parts[:i])
                check(parent in lists, f"{name} 的 {path} 缺少对应列表 {parent}")
    canvases = []
    for node in nodes:
        if node["kind"] != "canvas" or "path" in node:
            continue
        check("slot" in node and "editor" not in node, f"{name} 的局部画布应使用插槽")
        matches = providers.get((name, node["slot"]), [])
        check(len(matches) == 1, f"{name} 的 {node['slot']} 插槽需要一个出厂编辑器，得到 {matches}")
        canvases.extend(matches)
    return dict(fields=len(paths)-len(lists), lists=len(lists), actions=len(actions),
                canvases=canvases,
                slots=[n["slot"] for n in nodes if n["kind"] == "canvas" and "slot" in n])


def sample_values(name, ids):
    # Explicit upstream choices make the initial compositions renderable.
    sources = {"ct.canvas.image": "ct.canvas", "ct.puppet.video": "ct.puppet",
               "ct.process": "ct.decode", "ct.score": "ct.score.sheet"}
    if name in sources:
        return {"source": ids[sources[name]]}
    if name == "ct.canvas":
        # A non-empty drawing exercises the layer and puppet branches with the same input.
        points = [(0.20, 0.48), (0.40, 0.68), (0.60, 0.32), (0.80, 0.52)]
        stroke = {"color": "#197A91", "size": 0.08, "points": [{"x": x, "y": y} for x, y in points]}
        return {"layers": [{"$id": "art", "name": "山脊", "strokes": [stroke]}]}
    if name == "ct.puppet":
        return {"source": ids["ct.canvas"], "pins": [{"layer": "art", "x": .4, "y": .68,
                "keys": [{"t": 0, "x": .4, "y": .56}]}]}
    if name == "ct.layers.adjust":
        return {"source": ids["ct.canvas"], "adjustments": [{"layer": "art", "x": 8, "y": -3, "opacity": .75}]}
    if name == "ct.edit":
        return {"tracks": [{"name": "画面", "clips": [
            {"name": "沿山路向北", "source": ids["ct.canvas.image"], "duration": 4}]},
            {"name": "旁白", "clips": [{"source": ids["ct.tts"], "start": 2, "duration": 5}]}]}
    if name == "ct.score.sheet":
        return {"notes": [{"pitch": 60, "duration": 2, "velocity": 80}]}
    if name == "ct.score.tracks":
        return {"tracks": [{"name": "钢琴", "source": ids["ct.score.sheet"]}]}
    if name == "ct.rack":
        return {"source": ids["ct.tts"], "chain": [{"effect": "eq"}, {"effect": "width"}]}
    if name == "ct.wavefx":
        return {"source": ids["ct.score"], "lowDb": 2, "highDb": -1.5}
    if name == "ct.tts":
        return {"segments": [{"text": "沿着山脊，看云往北去。"}]}
    if name == "ct.subtitle":
        return {"audio": ids["ct.tts"], "cues": [{"text": "沿着山脊，看云往北去。", "end": 3}]}
    if name == "ct.tracks":
        return {"tracks": [{"$id": "first", "name": "首轨", "source": ids["ct.tts"]}]}
    if name == "ct.multitrack.insert":
        return {"source": ids["ct.tracks"], "inserts": [{"track": "first", "effect": ids["ct.fx.equalizer"]}]}
    if name == "ct.mixer":
        return {"tracks": [{"name": "旁白", "source": ids["ct.tracks"], "member": "first", "db": -3},
                           {"name": "钢琴", "source": ids["ct.score"], "db": -6, "x": .3}]}
    if name in ("ct.picture", "ct.rig"):
        row = {"source": ids["ct.canvas.image" if name == "ct.picture" else "ct.canvas"]}
        return dict(row, chain=[{"effect": "glow"}]) if name == "ct.picture" else dict(row, parts=[{"$id": "hill", "name": "山脊", "layer": "art"}])
    if name == "ct.singing":
        return {"notes": [{"lyric": "か", "duration": 2, "pitch": 62}]}
    if name == "ct.analysis":
        return {"source": ids["ct.score"]}
    if name == "ct.track.extract":
        return {"source": ids["ct.tracks"], "track": "first"}
    return {}


def observation(frame, label, identifier, revision, projection, transport=None):
    check(frame["id"] == identifier and frame["revision"] == revision, f"{label} 目标或修订错误")
    kind = frame["transport"]
    check(frame["format"] == projection and (not transport or kind == transport), f"{label} 输出格式错误")
    req = frame["request"]
    check(kind in ("av", "audio", "image", "opaque", "value", "bytes"), f"{label} 无法检查 {kind}")
    signal = req.get("signal", "both") if kind == "av" else kind
    if kind == "av":
        check(signal in ("both", "image", "audio"), f"{label} 未知音画请求 {signal}")
        check(("image" in frame) == (signal != "audio") and ("audio" in frame) == (signal != "image"),
              f"{label} 超出所请求的音画分量")
        if signal == "image":
            check("channels" not in frame and "latency" not in frame, f"{label} 单画面带有音频元数据")
    if signal in ("both", "image"):
        png = base64.b64decode(frame["image"], validate=True)
        check(png.startswith(PNG) and struct.unpack(">II", png[16:24]) == (req["width"], req["height"]),
              f"{label} 图像尺寸错误")
    if signal in ("both", "audio"):
        wave = base64.b64decode(frame["audio"], validate=True)
        check(wave.startswith(b"RIFF") and wave[8:12] == b"WAVE" and
              len(wave) >= 44 + 4 * req["frames"] * frame["channels"], f"{label} 音频长度错误")
    if kind in ("opaque", "value", "bytes"):
        check(("summary" if kind == "opaque" else kind) in frame, f"{label} 缺少内容")
    # Keep media bytes, sampling parameters and output metadata in the comparison;
    # session-specific handles and gesture state do not belong to the projection.
    fields = ("request", "transport", "format", "image", "audio", "channels", "latency", "bytes", "value", "summary")
    payload = {k: frame[k] for k in fields if k in frame}
    return {"transport": kind, "sha256": sha(json.dumps(payload, sort_keys=True, allow_nan=False).encode())}


def check_recall(c, space, label, frame):
    # Recalling a retained editor frame after another observation must select
    # exactly the former pixels, including that frame's theme and view.
    handle = frame["frame"]
    check(handle is not None, f"{label} 小图没有取得观察编号")
    fresh = c.call("frame.get", space=space, frame=handle)
    check(fresh["image"] == frame["image"], f"{label} 复看与原图不同")
    check(fresh.get("targets") == frame.get("targets"), f"{label} 复看时图内目标改变")
    check(fresh["frame"] not in (None, handle), f"{label} 复看没有独立编号")
    for index in (fresh["frame"], handle):
        check(c.call("frame.release", space=space, frame=index)["released"], f"{label} 归还失败")


def gui_only(args, env, work, specs, sdk):
    """A desktop entry can be installed and queried without MCP or business plugins."""
    profile = work / "gui-only"
    isolated = dict(env, CUTRANS_HOME=str(profile))

    def invoke(*rows):
        result = subprocess.run([args.host, "run", "--isolated"], env=isolated, text=True,
                                input="".join(json.dumps(row) + "\n" for row in rows),
                                check=True, timeout=60, stdout=subprocess.PIPE)
        lines = [json.loads(line) for line in result.stdout.splitlines()]
        check(len(lines) == len(rows) and not any("err" in row for row in lines), f"服务调用失败 {lines}")
        return lines

    def call(service, **values):
        return dict(op="service.call", args=dict(service=service, input=values))

    registry = dict(op="service.list", args={})
    check(invoke(registry) == [{"services": [], "providers": []}], "空宿主带有预装服务")
    installed = sdk.install_services(args.host, profile, args.plugins, env=isolated, services="gui")
    check(installed[-1:] == ["ct.gui"] and set(installed[:-1]) == {"ct.timeline", "ct.ui.schema", "ct.ui.canvas"},
          f"GUI 依赖没有按需安装 {installed}")
    selected = next(s for s in specs.values() if s.get("schema", {}).get("fields"))
    fields = dict(schema=selected["schema"], plugin=selected["name"])
    res, packages, gui, box, auto, custom = invoke(
        registry, dict(op="plugins", args={}),
        call("gui", width=720, height=540, dark=False, id=0, route="", event=""),
        call("canvas", width=640, height=480, aspect=2),
        call("schema", **fields, ui=None), call("schema", **fields, ui=selected["ui"]))
    check({(s["name"], s["service"]) for s in res["services"]}
          == {(name, service) for name in installed for service in specs[name].get("services", [])},
          f"GUI 服务注册不符 {res}")
    check({s["name"] for s in packages["plugins"]} == set(installed), "GUI 带入了额外包")
    check({p["name"] for p in res["providers"] if p["selected"] and p["available"] and p["enabled"]}
          == {n for n in installed if specs[n].get("services")}, f"GUI 服务选择错误 {res}")

    def walk(node):
        yield node
        for child in node.get("children", []):
            yield from walk(child)

    root = gui["value"]["root"]
    routes = {node["key"]:node["to"] for node in walk(root) if node["kind"] == "button" and "to" in node}
    check("tabs" not in gui["value"] and "outline" in {node["kind"] for node in walk(root)}
          and {"stage", "inspector"} <= set(routes.values()), f"官方桌面的根组件不完整 {root}")
    check(box["value"] == dict(x=0, y=80, width=640, height=320), "画布缩放与居中出错")
    check(auto["value"]["layout"] is None and custom["value"]["layout"] == selected["ui"],
          "属性表没有区分自动和预声明的布局")
    check(all(row["value"]["bounded"] == "slider" and row["value"]["segments"] == 3
              for row in (auto, custom)), "默认控件策略不符")
    return dict(installed=installed, routes=routes, canvas=box["value"], schema=selected["name"])


def canvas_replacement(args, env, work, sdk):
    """Uninstall the default canvas and reopen the official GUI with another provider."""
    author = work / "author.canvas"
    author.mkdir()
    (author / "plugin.json").write_text(json.dumps(dict(abi=49, name=author.name, title="左对齐画布",
                                                        services=["canvas"])))
    (author / "plugin.zig").write_text(LEFT_CANVAS)
    package = work / "author.canvas.cti"
    subprocess.run([sys.executable, "-B", Path(sdk.__file__).parent / "pack.py", author, package],
                   cwd=work, check=True, stdout=subprocess.DEVNULL)
    profile = work / "replacement"
    isolated = dict(env, CUTRANS_HOME=str(profile))
    sdk.install_services(args.host, profile, args.plugins, env=isolated, services=["gui", "mcp"])
    receipt = json.loads(subprocess.check_output([args.host, "run", "--isolated"], env=isolated,
        input=json.dumps(dict(op="install", args=dict(path=str(package)))) + "\n", text=True, timeout=45))
    check(receipt["name"] == author.name and receipt["services"] == ["canvas"], receipt)
    isolated["CUTRANS_PROVIDERS"] = json.dumps({"canvas":author.name})

    def connect():
        c = sdk.Client(args.host, home=profile, mode="isolated")
        c.env = isolated
        return c

    def inspect(c):
        box = c.call("service.call", service="canvas", input=dict(width=720,height=480,aspect=1))["value"]
        check(box == dict(x=0,y=0,width=480,height=480), "未切到左对齐画布")
        listing = c.call("service.list", service="gui")
        check(listing["services"] == [dict(service="gui",name="ct.gui")] and
              [item["name"] for item in listing["providers"] if item["selected"]] == ["ct.gui"],
              f"替换画布后官方桌面不可用 {listing}")
        providers = c.call("service.list", service="canvas")["providers"]
        check([item["name"] for item in providers if item["selected"]] == [author.name], providers)
        gui = c.call("service.call", service="gui", input=dict(width=720,height=480,dark=True,id=0,route="",event=""))
        return dict(root=gui["value"]["root"]["kind"], listed=listing["services"], canvas=box, providers=providers)

    states = {}
    with connect() as c:
        for name in ("ct.media", "ct.curve", "ct.space"):
            c.call("install", path=str(args.plugins / (name + ".cti")))
        c.call("env.create", environment=ENVIRONMENT)
        space = c.call("open", environment=ENVIRONMENT)["space"]
        comp = c.call("create", space=space, plugin="ct.space", values={})["id"]
        c.call("env.flush", space=space)
        before = c.call("state", space=space)
        check(set(before["packages"]) == {"ct.media", "ct.curve", "ct.space"}, "服务写入作品")
        states["selected"] = inspect(c)
        c.call("plugin.set", plugin="ct.ui.canvas", enabled=False)
        states["disabled"] = inspect(c)
        c.call("uninstall", plugin="ct.ui.canvas")
        states["removed"] = inspect(c)
    shot = Path(os.environ["CUTRANS_PROOF_DIR"]) / "canvas-reopened.png"
    targets = work / "reopened.json"
    command = [args.desktop, "--silent", "--studio", "--environment", ENVIRONMENT, "--id", str(comp),
               f"--nanoui-script=id:tab/inspector;id:tab/stage;id:stage/aspect;targets:{targets}",
               f"--nanoui-snapshot={shot}"]
    result = json.loads(subprocess.check_output(command, env=isolated, cwd=work, timeout=60))
    check(not result["message"] and result["zone"] == "space" and result["id"] == comp and
          result["revision"] == before["revision"] and shot.stat().st_size > 1000, result)
    # Free framing would fill the container with either implementation. A
    # 16:9 image in this taller container must anchor at the top, not center.
    rows = {row["id"]:row for row in json.loads(targets.read_bytes())}
    image = surface(rows, "image/stage")["pixels"]
    bounds = rows["bounds/image/stage"]["pixels"]
    check(image["y"] == bounds["y"] and image["h"] < bounds["h"] and
          abs(image["w"] * 9 / 16 - image["h"]) <= 1, (image, bounds))
    with connect() as c:
        states["reopened"] = inspect(c)
        states["reopened"]["desktop"] = dict(route=result["route"], revision=result["revision"],
                                              shot=file_sha(shot), image=image, bounds=bounds)
        after = c.call("state", space=c.call("open", environment=ENVIRONMENT)["space"])
        for key in ("revision", "comps", "packages"):
            check(before[key] == after[key], f"切换服务修改了作品的 {key}")
    # A fresh read of the catalogue must not reinstall the original canvas.
    check(sdk.install_services(args.host, profile, args.plugins, env=isolated, services="gui") == ["ct.timeline", "ct.gui"],
          "重装桌面时未复用已选择的服务")
    with connect() as c:
        states["refreshed"] = inspect(c)
        c.call("install", path=str(args.plugins / "ct.ui.canvas.cti"))
        states["restored"] = inspect(c)
    for label, state in states.items():
        default = [p for p in state["providers"] if p["name"] == "ct.ui.canvas"]
        check(bool(default) == (label in ("selected", "disabled", "restored")),
              f"提供者记录与实际安装情况不符 {label} {state}")
    return states


def mcp(args, env, specs, report, sdk):
    # An empty runtime has no MCP. Only the protocol service should be used
    # for bootstrap. Let this new MCP connection install all remaining CTIs.
    check(not Path(env["CUTRANS_HOME"]).exists(), "起始目录应为空")
    first = sdk.install_services(args.host, env["CUTRANS_HOME"], args.plugins, env=env, services=["mcp"])
    check(first == ["ct.mcp"], f"MCP 安装带入无关依赖 {first}")
    client = sdk.Client(args.host, home=env["CUTRANS_HOME"], mode="isolated")
    client.env = env
    ids = {}
    with client as c:
        check(c.call("plugins")["plugins"] == [specs["ct.mcp"]] and not c.call("env.list")["environments"],
              "引导时只应有 MCP 入口")
        for name, spec in specs.items():
            if name in first:
                continue
            result = c.call("install", path=str(args.plugins / (name + ".cti")))
            check(result == spec, f"{name} 安装回执不符")
        items = c.call("plugins")["plugins"]
        check(len(items) == FACTORY_COUNT and {item["name"]: item for item in items} == specs, "安装清单与包内容不一致")
        services = {(item["name"], item["service"]) for item in c.call("service.list")["services"]}
        expected = {(n, s) for n, spec in specs.items() for s in spec.get("services", [])}
        check(services == expected and {s for _, s in services} == {"mcp","gui","schema","canvas","encode.png","encode.wav"},
              f"服务未接回或发现错误 {services ^ expected}")
        for name, spec in specs.items():
            check(c.call("discover", plugin=name)["plugins"] == [spec], f"{name} 发现结果不符")
            report[name]["installed"] = True
            if spec.get("services"):
                report[name]["services"] = spec["services"]
        c.call("env.create", environment=ENVIRONMENT)
        space = c.call("open", environment=ENVIRONMENT)["space"]
        ordered = ["ct.tts", "ct.tracks", "ct.decode", "ct.canvas", "ct.puppet", "ct.score.sheet", "ct.score", "ct.canvas.image"]
        ordered.extend(sorted(n for n, spec in specs.items() if "schema" in spec and n not in ordered))
        for name in ordered:
            reply = c.call("create", space=space, plugin=name, values=sample_values(name, ids))
            ids[name] = reply["id"]
            report[name]["id"] = ids[name]
        state = c.call("state", space=space)
        revision = state["revision"]
        check(len(ids) == len(state["comps"]) == revision == COMPOSITIONS, "合成数量或修订不符")
        # Discover the installed implementations without producing audio, selecting an engine
        # or adding its data formats to the document.
        voice = dict(space=space, id=ids["ct.tts"], action="synthesize")
        choices = c.call("candidates", **voice, path="/provider")
        engines = sorted(row["value"] for row in choices["items"] if row["value"])
        check(engines == ["ct.speech.apple", "ct.speech.gsv5"], f"发声插件选项与安装结果不符 {engines}")
        resources = set()
        for engine in engines:
            fields = specs[engine]["implements"]["ct.speech.synthesis"]["args"]["fields"]
            form = c.call("candidates", **voice, path="", args=dict(provider=engine))["schema"]
            check(form["fields"]["options"]["fields"] == fields, f"{engine} 参数表与实现声明不符")
            report[engine]["options"] = sorted(fields)
            resources.update(field["format"] for field in fields.values() if field["type"] == "resource")
        check(resources == specs["ct.speech.assets"]["formats"].keys(), "语音资源格式未全部接回发声插件")
        report["ct.speech.assets"]["formats"] = sorted(resources)
        for name, i in ids.items():
            spec = specs[name]
            target = dict(space=space, id=i)
            comp = state["comps"][str(i)]
            check(comp["plugin"] == name and c.call("read", **target)["value"] == comp["values"], f"{name} 读取错位")
            expected = {f"{owner}/{key}" for owner, package in specs.items()
                        for key, decl in package.get("editors", {}).items() if decl["target"] == name}
            editors = c.call("editors", **target)["editors"]
            check(set(editors) == expected, f"{name} 可用编辑器不符")
            frame = c.call("observe", **target)
            report[name]["mcp"] = observation(frame, name, i, revision, spec["projection"])
            if spec["projection"] == "ct.av":
                report[name]["components"] = {}
                for signal in ("audio", "image"):
                    part = c.call("observe", **target, request={"signal": signal})
                    check(part["request"]["signal"] == signal and part[signal] == frame[signal],
                          f"{name} 的 {signal} 单取与整体不一致")
                    report[name]["components"][signal] = observation(part, name, i, revision, "ct.av", "av")
            if "player" in spec:
                player = c.call("observe", **target, player=name)
                report[name]["player"] = observation(player, name, i, revision, spec["projection"], spec["player"]["as"])
            if spec["projection"] == "ct.processor":
                # A processor has no picture or sound of its own.
                player = "ct.sound.audition"
                reply = c.call("observe", **target, player=player)
                heard = observation(reply, player + " " + name, i, revision, spec["projection"], "audio")
                report[player].setdefault("player", {})[name] = heard["sha256"]
            for editor in editors:
                owner, key = editor.split("/")
                decl = specs[owner]["editors"][key]
                by_theme, held = {}, []
                for theme in ("light", "dark", "light"):
                    reply = c.call("observe", **target, editor=editor, appearance=theme)
                    check(reply["editor"] == editor and reply["pointer"] == decl.get("pointer", False)
                          and not reply["preview"] and "appearance" not in reply["request"], f"{editor} 状态不符")
                    actual = observation(reply, editor, i, revision, spec["projection"], decl["as"])
                    if "image" in reply:
                        if held:
                            check(held[0].get("audio") == reply.get("audio"), f"{editor} 主题改变了监听音频")
                        held.append(reply)
                    check(by_theme.setdefault(theme, actual) == actual, f"{editor} 切回浅色后渲染改变")
                for original in held:
                    check_recall(c, space, editor, original)
                if editor not in ART_PREVIEWS:
                    check(by_theme["light"] != by_theme["dark"], f"{editor} 的辅助绘制未随外观切换")
                report[owner].setdefault("editors", {})[editor] = {
                    "recalls": len(held),
                    **by_theme["light"], "editorImage": {k:v["sha256"] for k,v in by_theme.items()},
                    "themeChangesEditor": by_theme["light"] != by_theme["dark"],
                }
            if "image" in frame:
                check_recall(c, space, name, frame)
                report[name]["mcpRecall"] = True
            if editors:
                projection = observation(c.call("observe", **target), name, i, revision, spec["projection"])
                check(projection == report[name]["mcp"], f"{name} 编辑器外观影响作品投影")
        # Include transitive code and format providers. Standalone editors stay outside the document.
        used = set(ids)
        for name in reversed(specs):
            if name in used:
                used.update(specs[name].get("requires", []))
        expected = {name: report[name]["digest"] for name in used}
        check(state["packages"] == expected and len(expected) == USED
              and not any(specs[n].get("editors") or specs[n].get("viewTypes") for n in used)
              and not used.intersection(engines + ["ct.speech.assets"]),
              f"作品引用图不符或独立编辑器被写入作品，预期 {USED} 包，依赖闭包 {len(expected)} 包，"
              f"差异 {set(state['packages'].items()) ^ set(expected.items())}")
        current = c.call("state", space=space)
        check(current["comps"] == state["comps"] and current["revision"] == revision, "MCP 观察改动了作品")
        for name, entry in report.items():
            entry["inDocument"] = name in used
            if entry["codeBytes"]:
                check("id" in entry or entry.get("editors") or entry.get("player") or entry.get("services")
                      or entry["linkedBy"] or name in CALLED or entry.get("options"),
                      f"{name} 没有执行、链接或动作选项覆盖")
            elif specs[name].get("viewTypes"):
                # A declaration-only provider is exercised through its consumers.
                # Count only editors whose pixels and frame recalls were checked.
                for key in specs[name]["viewTypes"]:
                    kind = f"{name}/{key}"
                    consumers = sorted(
                        f"{owner}/{editor}" for owner, package in specs.items()
                        for editor, decl in package.get("editors", {}).items()
                        if any(binding["type"] == kind for binding in decl.get("bindings", {}).values()))
                    check(not entry["inDocument"] and consumers, f"{kind} 没有接回视图或误入作品依赖")
                    for editor in consumers:
                        owner = report[editor.split("/")[0]]
                        check(name in owner["requires"] and owner["editors"][editor]["recalls"] > 0,
                              f"{editor} 未覆盖 {kind} 的声明和观察")
                    entry.setdefault("viewTypes", {})[kind] = consumers
            else:
                check(specs[name].get("formats") and (entry["inDocument"] or entry.get("formats")),
                      f"{name} 未覆盖格式声明")
    return ids, revision


def desktop(args, env, work, proof, specs, report, ids, revision):
    source = Path(env["CUTRANS_HOME"])
    relative = Path("Environments") / ENVIRONMENT

    def stamp(home):
        return disk.stamp(home / relative)

    def launch(name, editor, theme):
        label = editor or name
        snapshot = work / f"{theme}-{label.replace('/', '-')}.png"
        # Every window has its own copy, so many can be checked at once.
        home = work / f"{theme}-{label.replace('/', '-')}"
        subprocess.run(["/bin/cp", "-Rc", source, home], check=True)
        initial = stamp(home)
        command = [args.desktop, "--id", str(ids[name]), "--environment", ENVIRONMENT]
        command.append("--nanoui-" + theme)
        command.append(f"--nanoui-snapshot={snapshot}")
        if editor:
            command.append(f"--nanoui-script=resize:792x584;click:编辑器;id:menu/inspectors/{editor};")
        else:
            command.append("--nanoui-script=resize:384x792;")
        result = subprocess.run(command, env=dict(env, CUTRANS_HOME=str(home)), cwd=work, capture_output=True, timeout=90)
        check(result.returncode == 0, f"{label} 桌面退出 {result.returncode} · {result.stderr.decode(errors='replace')[-900:]}")
        check(snapshot.read_bytes().startswith(PNG), f"{label} 没有得到 {theme} 窗口截图")
        destination = proof / "factory" / theme / (label.replace("/", "-") + ".png")
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(snapshot, destination)
        body = json.loads(result.stdout)
        check(body["id"] == ids[name] and body["revision"] == revision and not body["preview"], f"{label} 窗口状态错误")
        labels = {item["label"] for item in body["controls"]}
        check(labels and body["editor"] == editor, f"{label} 控件或编辑器不符 {body['editor']} {sorted(labels)}")
        actual = observation(body["observation"], label, ids[name], revision, specs[name]["projection"])
        signal = body["observation"]["request"].get("signal", "both")
        expected = report[name]["mcp"] if signal == "both" else report[name]["components"][signal]
        check(actual == expected, f"{label} 桌面投影与 MCP 不同 {actual} {expected}")
        check(initial == stamp(home), f"{label} 看图或切换编辑器产生了写盘")
        if editor:
            check(editor in labels, f"{editor} 编辑画布未挂载")
            entry = report[editor.split("/")[0]]["editors"][editor]
        else:
            for canvas in report[name]["layout"]["canvases"]:
                check(canvas in labels, f"{name} 的局部画布 {canvas} 未挂载")
            entry = report[name].setdefault("desktop", {**actual, "controls": len(body["controls"])})
        hashes = entry.setdefault("screenshots", {})
        digest = file_sha(snapshot)
        check(digest not in hashes.values(), f"{label} 的明暗截图完全一致")
        hashes[theme] = digest
        shutil.rmtree(home)

    views = [(name, None) for name in ids]
    views += [(editor["target"], package["name"] + "/" + key)
              for package in specs.values() for key, editor in package.get("editors", {}).items()]
    with ThreadPoolExecutor(6) as pool:
        for theme in ("light", "dark"):
            list(pool.map(lambda view: launch(*view, theme), views))
            print(f"{theme} 已核对全部出厂合成与编辑器", flush=True)
    return file_sha(source / relative / "environment.json")


def interactions(args, env, work, proof, ids, revision, client_type):
    """Edit a private copy and compare the reopened logic with the exact expected changes."""
    home = shutil.copytree(env["CUTRANS_HOME"], work / "edit-profile")
    env = dict(env, CUTRANS_HOME=str(home))
    document = home / "Environments" / ENVIRONMENT
    initial = disk.read(document)
    results = {}

    def editor_point(name, tag, editor, box, key, *actions):
        # Reopen the same unedited composition and ask the editor for its
        # own artwork coordinates at the measured inspector dimensions.
        client = client_type(args.host, home=home, mode="isolated")
        client.env = env
        width, height = (box["pixels"][k] for k in ("w", "h"))
        with client as c:
            space = c.call("open", environment=ENVIRONMENT)["space"]
            frame = c.call("observe", space=space, id=ids[name], editor=editor, appearance="dark",
                           request=dict(width=width, height=height), delivery={"encoding":"none"})
            check(frame["revision"] == revision and frame["pointer"] and not frame["preview"],
                  f"{editor} 未返回可操作的编辑图")
            recalled = c.call("frame.get", space=space, frame=frame["frame"], delivery={"encoding":"none"})
            check(frame["targets"] == recalled["targets"], f"{editor} 复看时的目标不同")
            check((recalled["sourceWidth"], recalled["sourceHeight"]) == (width, height), editor)
            for handle in (recalled["frame"], frame["frame"]):
                check(c.call("frame.release", space=space, frame=handle)["released"], editor)
        selection = {}
        points = []
        for action in actions:
            hit, = [g for g in frame["targets"] if g["action"] == action and g["key"] == key]
            selection[action] = hit
            points.append(point(box, (hit["x"] + hit["w"]/2)/width, (hit["y"] + hit["h"]/2)/height))
        results[tag]["targets"] = selection
        return points

    def step(name, tag, script, delta, required, *, preview=False, measure=None):
        shot = proof / "factory" / (tag + ".png")
        if measure:
            targets = work / (tag + ".json")
            script += f"targets:{targets};"
        command = [args.desktop, "--id", str(ids[name]), "--environment", ENVIRONMENT,
                   "--nanoui-dark", f"--nanoui-snapshot={shot}", "--nanoui-script=resize:414x1040;" + script]
        result = subprocess.run(command, env=env, cwd=work, capture_output=True, timeout=60)
        check(result.returncode == 0, f"{name} · {tag} · {result.stderr.decode(errors='replace')[-900:]}")
        body = json.loads(result.stdout)
        check(body["revision"] == revision + delta and body["preview"] == preview and body["jobs"] == 0,
              f"{name} · {tag} 修订、预览或后台任务不符")
        controls = {row["label"]: row for row in body["controls"]}
        check(set(required) <= controls.keys(), f"{name} · {tag} 缺少 {set(required) - controls.keys()}")
        results[tag] = dict(revision=body["revision"], preview=preview, screenshot=file_sha(shot))
        if measure:
            rows = {r["id"]:r for r in json.loads(targets.read_bytes())}
            prefix = f"surface/{ids[name]}/{ids[name]}/{measure}/"
            key, = [key for key in rows if key.startswith(prefix)]
            item = surface(rows, key)
            results[tag]["geometry"] = {k:item[k] for k in ("id", "deviceScale", "pixels", "visiblePixels")}
            return item

    marker = disk.stamp(document)
    step("ct.tts", "speech-form", "click:生成配音;", 0, ["指定片段", "取消", "执行"])
    step("ct.wavefx", "audition-form", "click:试做一组新参数;click:取消;", 0, ["三段均衡", "采纳当前参数"])
    timeline = "ct.edit.editor/timeline"
    box = step("ct.edit", "timeline", "", 0, [timeline], measure=timeline)
    track = initial["comps"][str(ids["ct.edit"])]["values"]["tracks"][0]
    clip_key = f"/tracks/@{track['$id']}/clips/@{track['clips'][0]['$id']}"
    split, = editor_point("ct.edit", "timeline", timeline, box, clip_key, "split")
    press = f"down:{split};"
    step("ct.edit", "split-preview", press, 0, [timeline], preview=True)
    step("ct.edit", "split-cancel", press + "key:escape;up;", 0, [timeline])
    editor = "ct.mixer.faders/main"
    select = f"resize:792x584;click:编辑器;id:menu/inspectors/{editor};"
    meter = step("ct.mixer", "master", select, 0, [editor], measure=editor)
    grip, tick = editor_point("ct.mixer", "master", editor, meter, "/masterDb", "drag", "set-minus6")
    target = results["master"]["targets"]["set-minus6"]
    check((target["value"], target["unit"]) == (-6, "dB"), "目标刻度与显示值不符")
    drag = select + f"down:{grip};move:{tick};"
    step("ct.mixer", "fader-preview", drag, 0, [editor], preview=True)
    step("ct.mixer", "fader-cancel", drag + "key:escape;up;", 0, [editor])
    check(marker == disk.stamp(document), "参数表单、拖动预览或取消产生写盘")
    # The first track and effect are already chosen when a panel opens.
    step("ct.edit", "clip-name", "click:沿山路向北;click:片段名;type:晨光;key:enter;", 1, ["晨光"])
    step("ct.rack", "bypass", "click:旁通;", 2, ["效果", "旁通"])
    step("ct.wavefx", "eq", "click:低频;type:-3.5;key:enter;", 3, ["低频"])
    step("ct.mixer", "fader-commit", drag + "up;", 4, [editor])

    expected = initial["comps"]
    tracks = expected[str(ids["ct.edit"])]["values"]["tracks"]
    clip = tracks[0]["clips"][0]
    clip["name"] = "晨光"
    expected[str(ids["ct.rack"])]["values"]["chain"][0]["bypass"] = True
    expected[str(ids["ct.wavefx"])]["values"]["lowDb"] = -3.5
    expected[str(ids["ct.mixer"])]["values"]["masterDb"] = -6
    client = client_type(args.host, home=home, mode="isolated")
    client.env = env
    with client as c:
        space = c.call("open", environment=ENVIRONMENT)["space"]
        current = c.call("state", space=space)
        check(current["revision"] == revision + 4 and current["comps"].keys() == expected.keys(),
              "桌面修改后重开，修订或合成目录不符")
        for key, wanted in expected.items():
            got = current["comps"][key]
            if got != wanted:
                diff = {k: (v, got["values"].get(k)) for k,v in wanted["values"].items() if v != got["values"].get(k)}
                raise AssertionError(f"{wanted['plugin']} 桌面修改重开后错位 {str(diff)[:650]} · {results['master']['geometry']}")
        target = dict(space=space, id=ids["ct.edit"])
        c.call("action", **target, name="split", revision=current["revision"],
               args=dict(track=tracks[0]["$id"], clip=clip["$id"], at=1.5))
        parts = c.call("read", **target)["value"]["tracks"][0]["clips"]
        check(len(parts) == 2 and [p["name"] for p in parts] == ["晨光", "晨光"]
              and parts[0]["$id"] == clip["$id"] != parts[1]["$id"]
              and [p["duration"] for p in parts] == [1.5, 2.5], "分割未保留片段名、时长或正确身份")
        c.call("undo", space=space)
        restored = c.call("state", space=space)
        check(restored["revision"] == revision + 6 and restored["comps"] == expected, "无法整笔撤销分割")
        results["splitUndo"] = dict(revision=restored["revision"], names=[p["name"] for p in parts])
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("host", "desktop", "runtime", "plugins"):
        parser.add_argument("--" + arg, type=Path, required=True)
    args = parser.parse_args()
    if not all(path.is_absolute() for path in vars(args).values()):
        parser.error("所有参数请传入绝对路径")
    if args.runtime.is_dir():
        args.runtime /= "libcutrans-llvm.dylib"
    release = args.plugins.parent
    frozen = json.loads((release / "frozen.json").read_bytes())
    sys.path.insert(0, str(release / "SDK"))
    import client
    client_file = release / "SDK/client.py"
    check(Path(client.__file__).samefile(client_file) and
          file_sha(client_file) == frozen["sdk"]["client.py"], "未使用冻结 SDK 的 MCP 客户端")
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    specs, report = packages(args.plugins)
    binaries = {k: file_sha(v) for k, v in vars(args).items() if k != "plugins"}
    check(binaries == dict(host=frozen["headless"], desktop=frozen["binary"], runtime=frozen["compiler"]),
          "验收程序与冻结记录不符")
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        work = Path(tmp)
        profile = work / "profile"
        env = dict(CUTRANS_HOME=str(profile), CUTRANS_RUNTIME=str(args.runtime), HOME=tmp,
                   CFFIXED_USER_HOME=tmp, TMPDIR=tmp + "/", PATH="/no-tools")
        standalone = gui_only(args, env, work, specs, client)
        replacement = canvas_replacement(args, env, work, client)
        ids, revision = mcp(args, env, specs, report, client)
        print(f"原生入口安装 MCP，合计安装 {len(report)} 包并观察 {len(ids)} 份合成", flush=True)
        native = len(list((profile / "Cache").rglob("*.dylib")))
        check(native > 0, "空用户目录未产生本机插件代码")
        document = desktop(args, env, work, proof, specs, report, ids, revision)
        changes = interactions(args, env, work, proof, ids, revision, client.Client)
        check(all(file_sha(getattr(args, k)) == digest for k, digest in binaries.items()), "验收期间程序被替换")
        summary = dict(packages=len(report), compositions=len(ids), code=sum(bool(p["codeBytes"]) for p in report.values()),
                       services={n:s["services"] for n,s in specs.items() if s.get("services")},
                       players=sum("player" in p for p in report.values()),
                       editors=sum(len(p.get("editors", {})) for p in report.values()), nativeLibraries=native,
                       layouts=sum("layout" in p for p in report.values()), themes=["light", "dark"],
                       imageRecalls=sum(int(p.get("mcpRecall", False))
                                        + sum(e["recalls"] for e in p.get("editors", {}).values()) for p in report.values()),
                       themedEditors=sum(e["themeChangesEditor"] for p in report.values()
                                         for e in p.get("editors", {}).values()),
                       revision=revision, desktopMatchesMCP=True, noWrite=True)
        result = dict(summary=summary, binaries=binaries, sdk=frozen["archive"],
                      document=document, packages=report, editsOnCopy=changes, guiOnly=standalone,
                      canvasReplacement=replacement)
        (proof / "factory-matrix.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
        print(json.dumps(summary))


if __name__ == "__main__":
    main()
