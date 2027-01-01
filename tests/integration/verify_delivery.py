"""核对签名交付和已保存的各组测量。默认检查全部组，不会补跑缺少的试验。"""
import argparse
from collections import Counter
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from statistics import median
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from freeze import build, files, release, require, save, sha, verify

RECORDS = ROOT / ".local/task-records"
records = {}


def evidence(path, expected=None):
    data = path.read_bytes()
    digest = sha256(data).hexdigest()
    name = str(path.relative_to(RECORDS))
    require(records.setdefault(name, digest) == digest, f"核验过程中记录发生变化 {name}")
    require(expected is None or digest == expected, f"与原始摘要不一致 {name}")
    return data


def directory(task, number=build):
    return RECORDS / f"{task}{number}/proof"


def read(task, name, number=build):
    return json.loads(evidence(directory(task, number) / f"{name}.json"))


def signed(data, seal, host="host", desktop="desktop", sdk="sdk"):
    for field, key in ((host, "headless"), (desktop, "binary"), (sdk, "archive")):
        if field:
            require(data[field] == seal[key], f"与签名交付的 {key} 摘要不符")
    return data


def previous():
    return read("main", "freeze", 107)


def layout(seal):
    for script, arg in (("release_layout.py", "--compare-sources"), ("tooling/source_layout.py", "--delivery")):
        subprocess.run([sys.executable, "-B", ROOT / "tests" / script, arg], cwd=ROOT, check=True)
    tools = read("ver", "tooling")
    require(tools["product"] == seal["version"] and tools["tests"] and
            all(row["ok"] and row["count"] > 0 for row in tools["tests"].values()), "开发工具测试不完整")
    return dict(toolTests=sum(row["count"] for row in tools["tests"].values()))


def package(seal):
    require(read("main", "freeze") == seal, "托管记录与签名冻结清单不一致")
    require(not seal["acceptance"]["homeDevice"]["generation"] and
            not seal["acceptance"]["bareResources"]["requests"], "空首页或独立运行时提前创建资源")
    rebuilt = read("package", "standalone")
    for key in ("inputs", "source_tree", "app", "runtime", "sdk", "archive"):
        require(rebuilt[key] == seal[key], "独立重建不一致 " + key)
    require(not any(p.startswith(("plugins/", "sdk/", "examples/", "out/", "dev/"))
                    for p in seal["source_tree"]), "宿主输入含有外部开发目录")
    image = read("package", "image")
    require(image["mounted"] and image["app"] == seal["binary"] and not image["packages"] and
            image["digest"] == sha(release.parent / image["name"]), "镜像与签名应用不符")
    sdk = read("package", "isolated")
    expected = {Path(p).stem for p in seal["sdk"] if p.startswith("tests/test_") and p.endswith(".py")}
    require(sdk["build"] == build and sdk["archive"] == seal["archive"] and sdk["files"] == len(seal["sdk"]) and
            "test_protocol" in expected and sdk["tests"] == {name: "identical" for name in expected},
            "独立 SDK 测试未通过或未覆盖完整 SDK")
    for name in ("main", "package"):
        cold = read(name, "offline")
        require(cold["binary"] == seal["binary"] and cold["compiler"] == seal["compiler"] and
                cold["appOnly"] and not cold["explicitRuntime"] and cold["missingEmbeddedRejected"]
                and cold["cold"] and cold["rebuilt"], "空机或断网复验不全")
    return dict(dmg=image["digest"], sdkFiles=sdk["files"], hostInputs=len(seal["source_tree"]))


def distribution(seal):
    ship = read("ship", "release-plugins")
    require(ship["sdk"] == seal["archive"] and ship["keptDist"] and
            ship["repository"] == sha(release / "插件仓库/index.json") and
            ship["factory"] == sha(release / "Plugins/index.json") and
            ship["sources"] == sha(release / "Plugins/sources.json"), "发行源变动")
    upgrade = read("deploy", "package-changes", 108)
    changes = read("deploy", "package-changes")
    names = set(changes["packages"])
    repository = json.loads((release / "插件仓库/index.json").read_bytes())["packages"]
    inventory = {p["name"]: p["digest"] for p in repository}
    require(upgrade["previous"] == "Cutrans 0.45 · 构建 107" and
            upgrade["current"] == changes["previous"] == "Cutrans 0.46 · 构建 108" and
            changes["current"] == release.name and upgrade["abi"] == changes["abi"] == "46" and
            changes["unchangedCount"] == changes["total"] == len(names) == ship["packages"] + 1 and
            inventory == {k: r["after"] for k, r in changes["packages"].items()} and
            all(set(upgrade[k]) == names for k in ("changed", "ctiChanged", "manifestChanged")) and
            not any(changes[k] for k in ("changed", "ctiChanged", "manifestChanged", "llvmChanged", "attachmentsChanged")) and
            all(upgrade["packages"][k]["before"] != upgrade["packages"][k]["after"] == row["before"] == row["after"]
                for k, row in changes["packages"].items()), "跨 ABI 发布、后续复核或发行包摘要不一致")
    offline = read("deploy", "all-offline")
    require(offline["packages"] == inventory and offline["installed"] == len(names) and
            all(offline[k] for k in ("offline", "serverStopped", "cacheRemoved", "downloadsRemoved", "unchanged")),
            "空用户停服并移出缓存后没有重开全部安装包")
    deployed = read("deploy", "deployment")
    require(deployed["status"] == "complete" and deployed["verifiedAgainstRehearsal"] and
            deployed["user"]["receipts"] == len(names) and deployed["unchangedOtherUserFiles"] and
            deployed["independent"] and not deployed["inventoryCode"] and not deployed["switch"] and
            deployed["unchangedSource"] and deployed["unchangedPackages"], "模拟区核对失败或发生意外切换")
    eq = signed(read("deploy", "eq-flow"), seal, "headless", "binary", "archive")
    comp, audio, cache = eq["comparison"], eq["audio"], eq["offline"]
    require(eq["update"]["plugin"] == "ct.fx.equalizer" and eq["update"]["installed"] == 1 and
            comp["sampleCount"] == 48000 and comp["dryIdentical"] and
            comp["expectedHalf"] == audio["newOffline"]["wet"] == audio["newAfterUpdate"]["wet"] and
            audio["oldOffline"]["wet"] == audio["first"]["wet"] and cache["serverStopped"] and
            not cache["afterRemoval"] and len(cache["regenerated"]) == cache["cacheEntriesBefore"] > 0,
            "EQ 更新、离线重建或干湿声检查不符")
    gui = read("deploy", "gui-install/results")
    update = read("deploy", "plugin-update/results")
    require(gui["catalogueSize"] == len(names) and len(gui["receipts"]) == 8 and
            gui["binary"] == update["binary"] == seal["binary"] and len(update["identicalCUT"]) == 3 and
            update["offline"]["serverStopped"] and len(update["manifestChanged"]) == 3, "桌面安装与重新打开")
    for name, changed in update["manifestChanged"].items():
        old, new = update["before"], update["after"]
        require(old["pins"][name] != new["pins"][name] and
                (old["manifests"][name] != new["manifests"][name]) == changed, "升级后的包身份 " + name)
    return dict(packages=len(names), eqSamples=comp["sampleCount"], regenerated=len(cache["regenerated"]))


def editors(seal):
    peers = signed(read("deploy", "frontends"), seal)
    require(peers["rebuiltMcpMatchesRelease"] and set(peers["cases"]) == {"runtime", "services", "install", "mcp"}
            and all(not x["exit"] for x in peers["cases"].values()), "前端和入口服务复核缺项")
    views = signed(read("ver", "signed-views"), seal, "headless", "binary", "archive")
    require(len(views["tests"]) == 5 and all(not x["returncode"] for x in views["tests"].values()), "视图交接与加载")
    examples = signed(read("examples", "examples-signed"), seal, "headless", None, "archive")
    abi = read("ver", "source-abi")
    require(abi["version"] == seal["version"] and abi["abi"] == 46 and all(
            seal["sdk"]["validator/" + p] == h for p, h in abi["validator"].items()), "SDK 与源码核对不一致")
    require(examples["manifests"] == abi["independent"] == examples["installedAndReopened"] + 1 and
            [x["name"] for x in examples["declarationOnly"]] == ["test.pitch32"] and
            set(examples["evidence"]) == {"abi46.json", "abi46-additional.json"}, "示例包安装与重开")
    for name, digest in examples["evidence"].items():
        evidence(directory("examples") / name, digest)
    report = read("matrix", "factory-matrix")
    signed(report["binaries"], seal, sdk=None)
    stats = report["summary"]
    require(report["sdk"] == seal["archive"] and stats["desktopMatchesMCP"] and stats["noWrite"] and
            stats["packages"] == len(list((release / "Plugins").glob("*.cti"))) and
            all(stats[k] for k in ("compositions", "players", "editors")), "出厂包、入口核对或只读验证不完整")
    nav = read("nav", "navigation-matrix/matrix")["gui"]
    require(nav["space-return"]["time"] == 12.25 and nav["space-sync"]["time"] == 12.75 and
            all((nav[k]["time"], nav[k]["rulerFirst"], nav[k]["rulerSpan"]) == (12.375, 11.125, 5)
                for k in ("puppet-sync", "audio-sync")), "多层定位")
    observation = signed(read("more", "observations"), seal, sdk=None)
    require(observation["commits"] == dict(before=.25, gui=.75, mcp=.5, undo=.75, revision=5), "观察现场不符")
    require(read("more", "compute41")["unchangedFiles"] == 63, "计算与编辑器未隔离")
    return dict(installed=examples["installedAndReopened"], matrix=stats)


def regression(seal):
    history = read("final", "regression")
    signed(history["inputs"], seal, "headless", "binary", "archive")
    require(history["inputs"]["plugins"] == sha(release / "Plugins/index.json"), "主回归使用的插件与交付不符")
    latest = {r["case"]: r["returncode"] for r in history["runs"]}
    failures = [name for name, code in latest.items() if code]
    require(not failures and len(latest) == 13, f"主回归仅有 {len(latest)} 组记录，失败项 {failures}")
    joint = signed(read("final", "joint-check"), seal, "headless")
    require(joint["runs"] == history["runs"] and joint["inputs"] == history["inputs"] and
            len(joint["suites"]) == 36 and joint["effects"] == 33 and joint["toolCount"] == 96 and
            joint["reports"], "联合验收记录不完整")
    for name, digest in joint["reports"].items():
        evidence(directory("final") / (name + ".json"), digest)
    pause = joint["timing"]["fiveSeconds"]
    require(joint["timing"]["underruns"] == 0 and pause["elapsed_ns"] >= 5_000_000_000 and
            pause["start_ns"] <= pause["sent_ns"] < pause["received_ns"] < pause["start_ns"] + pause["elapsed_ns"]
            and len(pause["streams"]) == 2 and all(
                s["frames"] >= 240000 and s["missing_frames"] == 0 and s["edit_to_callback_ns"] > 0
                for s in pause["streams"].values()), "桌面阻塞期间编辑或声音不连续")
    return dict(cases=len(latest), suites=len(joint["suites"]), guiStall=pause,
                failedAttempts=[r["case"] for r in joint["runs"] if r["returncode"]])


def pressure(seal):
    units = evidence(directory("main") / "units.log").decode().splitlines()
    require(units[-1].endswith(" 0 failed.") and int(units[-1].split()[0]) > 0, "宿主单测失败或未结束")
    mock = read("trial", "instance-mock")
    item = mock["shrink"]
    require(mock["square"]["cold"]["result"] == mock["square"]["warm"]["result"] and
            item["instances"] == dict(creates=1, hits=1, destroys=1) and
            item["shrunk"] == 1 and item["shrunkBytes"] == 8192 and
            not item["memory"]["current"]["bytes"] and
            item["memory"]["allocations"] == item["memory"]["releases"], "SDK 模拟运行资源收缩不完整")
    # Shared Zig tests ran against the previous candidate. Check their host
    # modules, including transitive imports, before reusing the measurements.
    def host_modules(manifest):
        return {k: v for k, v in manifest["inputs"].items()
                if k.startswith("src/host/") and k != "src/host/version.zig"}
    require(host_modules(seal) == host_modules(read("main", "freeze", 108)), "共享单测的宿主代码有变，需要重新测试")
    cache = read("cache", "pressure", 108)
    shrink = read("shrink", "shrink", 108)
    race = read("shrinkrace", "race", 108)
    for suite in (cache, shrink, race):
        require(suite["sources"] and all(sha(ROOT / p) == seal["inputs"][p] == digest for p, digest in suite["sources"].items()),
                "单测后源文件发生变化，请复验")
    require(cache["passed"] and cache["tests"] > 0 and cache["cases"], "投影缓存压力单测未完成")
    require(shrink["scope"] == "unit" and any("sustained critical" in r["cmd"] and "ReleaseFast" in r["cmd"]
                                            for r in shrink["runs"]), "持续严重压力测试缺失")
    for row in shrink["runs"]:
        require(row["cmd"] and row["passed"] > 0 and not row["failed"] and not row["exit"], row["source"])
        evidence(directory("shrink", 108) / row["source"], row["sha256"])
    repeat = race["iterations"]
    require([r["iteration"] for r in repeat] == list(range(1, 49)) and
            all(r["passed"] == 5 for r in repeat), "并发收缩重复试验未完成")
    evidence(directory("shrinkrace", 108) / "race.log", repeat[-1]["sha256"])
    return dict(host=units[-1], cache=cache["cases"], pool=sum(r["passed"] for r in shrink["runs"]), race=len(repeat))


def prediction(seal):
    stream = read("cache", "stream-pressure", 108)
    sequence = ["render", "start", "paint", "done", "exit", "join", "release"]
    p = stream["pressure"]
    require(stream["runtime"] == seal["compiler"] and stream["package"] == read("latest", "targets")["package"] and
            p["renders"] == 5 and p["prefetched"] == 3 and
            stream["pressure_events"] == sequence * 8 and p["beforeBytes"] > p["warningBytes"] > 0 and
            not p["criticalBytes"] and not p["newGuessesDuringPause"] and p["scheduledHits"] == 1 and
            p["heldPixelBytes"] == p["rebuiltPixelBytes"] > 0 and p["resumedBytes"] == p["beforeBytes"],
            "压力期间的预取与释放记录不符")
    return p


def diagnostics(seal):
    task, prefix = ("meter", "") if build >= 112 else ("diag", "signed/")
    data = signed(read(task, prefix + "runtime-resources"), seal, sdk=None)
    rt = data["runtime"]
    busy, reduced, reused = (rt[k] for k in ("borrowed", "reduced", "reused"))
    require(not data["dev"] and busy["leases"] == 2 and busy["active"] == 1 and not busy["trimmed"] and
            busy["scratch"]["managedBytes"] == 512 and busy["detached"]["managedBytes"] == 192,
            "资源页未复核实际借用和独立持有的存储")
    require(reduced["shrunk"] == reduced["idle"] == 2 and reduced["shrunkBytes"] == 768 and
            reduced["bytes"] + reduced["shrunkBytes"] == reused["bytes"] == rt["before"]["bytes"] and
            reused["creates"] == reduced["creates"] and reused["hits"] == reduced["hits"] + 2,
            "收缩后没有复用原来的两份对象")
    live, trimmed = rt["during"], rt["trimmed"]
    if build >= 113:
        rescue, partial = rt["rescue"], rt["partial"]
        require(live["destroying"] == live["idle"] == rescue["destroying"] == rescue["idle"] == 1 and
                rescue["creates"] == live["creates"] and rescue["hits"] == live["hits"] + 1 and
                partial["trimmed"] == partial["idle"] == trimmed["trimmed"] == 1 and
                [e["provider"] for e in partial["entries"]] == ["test.alpha"],
                "慢析构阻断了另一实例的借用或本轮重复清理")
    else:
        require(live["destroying"] == trimmed["trimmed"] == 2, "历史清理记录与签名交付不符")
    require(not trimmed["bytes"] and not trimmed["unknownCount"] and
            rt["editedAndReadDuringDrop"] and rt["viewAndWorkUnchanged"] and rt["afterUninstall"]["idle"] == 1,
            "回收期间不能编辑或版本卸载范围错误")
    for theme in ("light", "dark"):
        screen = data[theme]
        small, expanded = screen["reduced"], screen["expanded"]
        require(screen["revision"] == 1 and small["pressure"]["lastLevel"] == "warning" and
                small["pressure"]["processBytes"] > 0 and small["idle"] == 1 and small["shrinkBytes"] == 384 and
                small["bytes"] + 384 == expanded["bytes"] and expanded["creates"] == small["creates"] and
                expanded["hits"] > small["hits"] and not screen["after"]["idle"] and
                screen["before"]["cache"]["currentBytes"] == screen["after"]["cache"]["currentBytes"] > 0,
                f"桌面收缩、恢复与原帧持有 {theme}")
        evidence(directory(task) / f"{prefix}shrunk-{theme}.png")
    return dict(shrunk=reduced["shrunk"], bytes=reduced["shrunkBytes"], retainedWhileBusy=busy["activeBytes"])


def heap(seal):
    initial = read("gsvclear", "initial-breakdown", 108)
    evidence(directory("gsvprobe", 108) / "initial.json", initial["initialSHA256"])
    summary = read("gsvprobe", "summary")
    for name, digest in summary["sha256"].items():
        if name.endswith(".py"):
            require(sha(ROOT / "tests/system/resources" / name) == digest, "堆测原始脚本有变 " + name)
        else:
            number = build if name in ("release.json", "critical.json") else 108
            evidence(directory("gsvprobe", number) / name, digest)
    for kind in ("original", "packed", "unpacked"):
        case = read("gsvprobe", kind, 108)
        require(case["sample"] == summary["sample"] and case["onnx"] == summary["onnx"] and
                Counter(t["threshold"] for t in case["trials"]) == {0: 2, 1048576: 2} and
                all(t["outputs"] == [summary["rawPCM"]] * 3 for t in case["trials"]),
                "独立语音库比较缺少相同输入和输出 " + kind)
    critical = read("gsvprobe", "critical")
    one, = critical["runs"]
    require(critical["critical"] and critical["host"] == seal["headless"] and one["pcm"] == summary["observedPCM"],
            "严重压力下的语音与对照版本不符")
    trace = {v["label"]: v for v in one["events"]}
    for i in (0, 1):
        ready, clean = trace[f"ready{i}"], trace[f"clean{i}"]
        require(ready["instances"] > 0 and clean["trimmed"] and not clean["instances"] and
                clean["pressure"]["lastLevel"] == "critical", "强制清理后无法重建或计量未归零")
    measures = {}
    pcm = set()
    for group, expected in (("baseline", previous()), ("release", seal)):
        data = read("gsvprobe", group, 108 if group == "baseline" else build)
        require(data["host"] == expected["headless"] and data["rounds"] > 0, "堆跟踪的宿主或轮数不符")
        counts = Counter(r["name"] for r in data["runs"])
        require(counts["normal"] == counts["largeOff"] >= 2 and counts["stacks"] > 0, "缺缓存开关或分配栈对照")
        runs = measures[group] = []
        for run in data["runs"]:
            kind = run["name"]
            rows = {v["label"]: v for v in run["events"]}
            clean = rows["clean0"]
            require(all(k in rows for k in ("opened", "ready0", "accepted", "observed", "preRelief",
                                             "postRelief", "closed")) and
                    rows["ready0"]["instances"] > 0 and clean["liveBytes"] > 0 and clean["footprint"] > 0 and
                    not any(clean[k] for k in ("instances", "unknown", "scratch", "detached")) and
                    not rows["closed"]["instances"] and rows["closed"]["creates"] == rows["closed"]["destroys"],
                    f"堆跟踪缺少推理、释放或关闭空间的证据 {kind}")
            if kind.startswith("stacks"):
                require(clean["stackBytes"] and clean["largestStacks"], "缺 malloc 的分配栈")
            require(kind.endswith("Off") == (run["env"].get("MallocLargeCache") == "0"), "缓存变量不符")
            pcm.add(run["pcm"])
            runs.append(dict(mode=kind, live=clean["liveBytes"], footprint=clean["footprint"],
                             pressureReturn=run["pressureReturn"], afterRelief=rows["postRelief"]["footprint"],
                             emptyLarge=any("Large (empty)" in row for row in clean["vmSummary"]),
                             closed=rows["closed"]["footprint"]))
    require(pcm == {summary["observedPCM"]}, "堆跟踪改变了输入或生成结果")
    return measures


def voice(seal):
    native = read("voice", "native")
    folder, = (release / "Packages/ct.speech").glob("*/files")
    built = read("voice", "isolated-cti")
    require(built["isolated"] and built["signedHeadless"] == seal["headless"] and
            built["attachment"] == native["voiceLibrary"] and
            built["sha256"] == sha(release / "Plugins/ct.speech.cti") and
            built["package"] == read("gsvprobe", "release")["packages"]["ct.speech"], "语音包未在独立目录复现")
    require(native["voiceLibrary"] == sha(folder / "libcutrans-voice.dylib") and
            native["sourceDigest"] == sha(folder / "SHA256SUMS.txt"), "原生语音库或清单与发行包不符")
    require(native["concurrentSessions"] > 1 and native["sharedEnvironment"] and native["released"] and
            set(native["dftLengths"]) == {2048, 1280} and native["dftAlignmentBytes"] == 64 and
            native["dftIdentical"], "原生并发会话、释放或地址对齐未复核")
    match = native["signedComparison"]
    require(match["referenceHost"] == previous()["headless"] and match["currentHost"] == seal["headless"] and
            match["entries"] == len(match["samples"]) and match["entries"] >= 10, "跨版本语音复核不全")
    readings = read("voice", "g2pw-readings")
    packed, mapped = read("voice", "g2pw-speech", 108), read("voice", "g2pw-mapped-speech")
    require(readings["summary"]["identical"] and readings["summary"]["lines"] == len(readings["readings"]) and
            len(mapped) == 3 and {r["test"] for r in packed} == {r["line"] for r in mapped}, "多音字对照缺失")
    for line in mapped:
        ref = [r for r in packed if r["test"] == line["line"]]
        require(line["voice"] == native["voiceLibrary"] and line["trials"] and len(ref) == 2 and
                len({(r["samples"], r["sha256"]) for r in [*line["trials"], *ref]}) == 1, "多音字语音样本发生变化")
    data = read("voice", "voice-instances")
    require(data["host"] == seal["headless"] and data["complete"], "声库签名复核未完成")
    events = {row["label"]: row for row in data["events"]}
    warm, small, twice, restored = (events["gsv." + k] for k in ("warm", "shrunk", "shrunkAgain", "afterShrink"))
    require(small["idle"] == 1 and not small["knownBytes"] and
            0 < small["bytes"] == twice["bytes"] < warm["bytes"] == restored["bytes"] and
            restored["creates"] == warm["creates"] and restored["hits"] == warm["hits"] + 1 and
            events["gsv.trim"]["trimmed"] and not events["gsv.trim"]["bytes"], "语音收缩、复用或清理不符")
    takes = data["takes"]
    prior = read("voice", "voice-instances", 107)
    require(prior["host"] == match["referenceHost"] and prior["bankPcm"] == match["banks"] == data["bankPcm"] and
            set(prior["takes"]) == set(match["samples"]) and all(
                prior["takes"][k]["pcm"] == takes[k]["pcm"] == pcm and
                prior["takes"][k]["args"] == takes[k]["args"] for k, pcm in match["samples"].items()),
            "声库或生成结果与实际历史样本不一致")
    labels = ("gsv.cold", "gsv.warm", "gsv.afterShrink", "gsv.referenceBack", "gsv.rebuilt",
              "private.gsv", "partial.gsv", "partial.repeat")
    require(len({takes[k]["pcm"] for k in labels}) == 1 and
            takes["gsv.reference"]["pcm"] != takes["gsv.cold"]["pcm"] and
            len({v["wordsAndTiming"] for v in data["recognition"].values()}) == 1 and
            not events["asr.trim"]["bytes"] and events["private.asr"]["rejected"] > 0, "语音重建或识别不符")
    costs = read("voice", "voice-instance-cost")
    require(costs["complete"] and costs["host"] == seal["headless"] and
            costs["cancelToCleanupMs"] >= costs["cancelToReleaseMs"] >= 0 and
            not costs["gsvExit"] and all(len(costs["pairs"][key]["milliseconds"][path]) == count
                for key, count in (("bank", 8), ("asr", 4), ("gsv", 4)) for path in ("rebuild", "reuse")) and
            {v["pcm"] for v in costs["takes"].values()} == {takes["gsv.cold"]["pcm"]} and
            len({v["wordsAndTiming"] for v in costs["recognition"].values()}) == 1, "复用计时、输出或取消回收缺证")
    gui = read("voice", "voice-gui")
    first = signed(read("voice", "voice-resources"), seal, "executable", sdk=None)["takes"][0]
    require(gui["desktop"] == seal["binary"] and gui["before"] == gui["afterDiscard"] and
            gui["afterRemoval"] == gui["after"] == gui["before"] + 1 and gui["pcm"] == first["pcm"] and
            gui["fullPcm"] == first["fullPcm"] == first["fullPreview"] == takes["gsv.cold"]["pcm"],
            "桌面不能丢弃、采纳或重开播放同一段语音")
    return dict(warm=warm["bytes"], shrunk=small["bytes"], restored=restored["bytes"], cancelMs=costs["cancelToCleanupMs"])


def observations(seal):
    growth = signed(read("latest", "report"), seal, sdk=None)
    require(growth["ok"] and growth["sdkApi"] == seal["sdk"]["api/Cutrans.zig"], "独立插件未通过")
    old = read("blindgrowth", "report", 107)
    signed(old, previous(), sdk=None)
    require(old["source"] == growth["source"] and old["mcp"]["normal"]["growth"]["value"] ==
            growth["mcp"]["normal"]["growth"]["value"], "增长试验的作者代码或输出变化")
    timings = {}
    for k in ("headlessLatest", "cancellation"):
        event = growth["mcp"][k]
        require(event["interrupted"]["err"] == "Superseded" and not event["settled"]["scratch"]["bytes"] and
                not event["settled"]["leases"], f"取消后仍持有资源 {k}")
        timings[k] = [old["mcp"][k]["reclaimMs"], event["reclaimMs"]]
    pending = signed(read("latest", "pending34"), seal, sdk=None)
    evidence(directory("latest") / "pending34.png", pending["gui"]["snapshot"])
    require(pending["sdk_header"] == seal["sdk"]["api/Cutrans.h"], "异步测试未使用同一 SDK")
    for key, outcome in (("exact_survived", "done"), ("all_left", "cancel")):
        trace = pending["gui"]["three_connections"][key]
        require(trace["bytes"] == 3840 * 2160 * 4 and trace["events"][-4:] == [outcome, "exit", "join", "release"],
                "三连接观察未完成或提前释放 " + key)
    result = signed(read("latest", "targets"), seal, "headless")
    require(result["passed"], "观察等待的对照未完成")
    pool = read("latest", "thread-admission")
    latest = [s["threads"] for s in pool["samples"] if s["stage"].startswith("latest ")]
    require(pool["host"] == result["headless"] and pool["package"] == result["package"] and
            not pool["exitCode"] and len(latest) == 2 and latest[1] == latest[0], "重复最新请求时线程数量不稳定")
    evidence(directory("latest") / "targets.png", result["screenshot"])
    for name in ("serve", "gui"):
        data = result[name]
        trace = data["timeline"]
        require(data["sameTarget"]["previous"] == "Superseded" and
                all(data[k]["previous"] != "Superseded" for k in
                    ("acrossTargets", "otherObserver", "otherView", "otherSpace", "exact", "explicitVsDefault")),
                f"观察的替换范围错误 {name}")
        require(data["disconnect"]["untilReleaseMs"] < 1100 and
                trace["disconnect"][-4:] == ["cancel", "exit", "join", "release"] and
                trace["halfClose"][-4:] == ["done", "exit", "join", "release"], f"断开与半关闭 {name}")
        for key in ("sameSourceSlots", "resize"):
            events = Counter(trace[key])
            require(events["cancel"] == events["done"] == 1 and events["join"] == events["release"] == 2,
                    f"替换与保留的观察未独立收尾 {name}/{key}")
    require(result["serve"]["sameTarget"]["fresh"] == result["gui"]["sameTarget"]["fresh"], "两端画面不同")
    return dict(serve=result["serve"]["sameTarget"], gui=result["gui"]["sameTarget"],
                reclaimMs107And109=timings, latestThreadDelta=pool["latestThreadDelta"])


def media(seal):
    prior = signed(read("preparebase", "prepare-input", 108), previous())
    data = signed(read("prepare", "prepare"), seal)
    sdk = read("prepare", "independent")
    require(sdk["sdk"] == seal["archive"] and set(sdk["plugins"]) == set(data["plugins"]) and
            all(data["plugins"][k] == h == sha(release / "Plugins" / (k + ".cti")) for k, h in sdk["plugins"].items()),
            "独立 SDK 重建的三维插件与交付不符")
    require(prior["ok"] and data["ok"] and prior["captureOnly"] and not data["captureOnly"] and
            prior["host"] == data["referenceHost"] and prior["reference"] == data["reference"] and
            prior["preview"]["rgba"] == data["preview"]["rgba"],
            "三维模型、视频或拾取与基线不符")
    for name in ("scene", "video"):
        require(data["cancel"][name]["superseded"], f"旧请求未撤销 {name}")
        require(data[name]["request"] == prior[name]["request"] and data[name]["rgba"] == prior[name]["rgba"],
                f"桌面在同一取景下的画面变化 {name}")
        for task, sample in (("preparebase", prior), ("prepare", data)):
            require(sample["cold"][name]["rgba"] == data["reference"][name], f"冷算与基线不一致 {name}")
            evidence(directory(task, 108 if task == "preparebase" else build) / f"prepare-{name}.png",
                     sample[name]["screenshot"])
    m, zero = data["memory"], data["zero"]["resources"]
    require(m["before"]["idle"] == m["critical"]["trimmed"] == 1 and not m["warning"]["shrunk"] and
            not m["critical"]["bytes"] and m["restored"]["creates"] == m["before"]["creates"] + 1 and
            not zero["creates"] and zero["rejected"] > 0, "资源复用、释放、重建或零预算测试不完整")
    closed = data["afterClose"]
    require(not closed["bytes"] and not closed["cache"]["currentBytes"] and not closed["cache"]["outputBytes"]
            and closed["scratch"]["allocations"] == closed["scratch"]["releases"] > 0, "关闭后仍有未释放的缓存或临时区")
    preview = read("prepare", "preview-cross")
    require(len(preview["runs"]) == 8, "交错测量 107 与 109 的次数不全")
    for label, version in (("107", prior), ("109", data)):
        rows = [r for trial in preview["runs"] if trial["host"] == version["host"] for r in trial["rows"]]
        ns = [n for r in rows for n in r["elapsedNs"]]
        require(len(rows) == 12 and len(ns) == preview[label]["n"] == 132 and
                median(ns) == preview[label]["medianNs"] and all(
                    r["request"] == version["preview"]["request"] and r["rgba"] == version["preview"]["rgba"]
                    and len(r["elapsedNs"]) == 11 for r in rows), "预览的输入、画面或计时有变 " + label)
    return dict(reference=data["reference"], settledNs={k: v["settledByNs"] for k, v in data["cancel"].items()},
                private=zero["rejected"], previewNs={k: preview[k]["medianNs"] for k in ("107", "109")})


def gpu(seal):
    report = signed(read("gpu", "metal-chain"), seal, sdk=None)
    native, calls = report["native"], report["mcp"]
    require(native["sha256"] == read("gpu", "pre/metal-native")["sha256"] == calls["first"]["hash"] ==
            calls["rebuilt"]["hash"] == report["zeroBudget"]["hashes"][0] and report["gui"]["edit"] == [10, 90],
            "Metal 对照、零预算、重建后画面或桌面修改不符")
    pair, when = report["simultaneous"], native["submissionLifetime"]
    held, released = pair["protected"], pair["released"]
    require(held["leases"] == held["detached"]["unknownCount"] == when["heldAfterOwnerDrop"] == 2 and
            not released["bytes"] and not released["detached"]["unknownCount"] and not when["afterCompletion"],
            "在途纹理提前释放或最后一位使用者未回收")
    r = report["resources"]
    require(r["reused"]["creates"] == 3 and not r["trimmed"]["bytes"] and not r["final"]["bytes"],
            "Metal 实例回收不完整")
    return dict(rgba=native["sha256"], held=held["leases"], released=when["afterCompletion"])


def work(seal):
    item = signed(read("work", "work-check"), seal, "headless")
    inventory = read("work", "current-work")
    require(files(ROOT / item["environment"]) == inventory["all"] and
            len(inventory["all"]) == item["originalUnchanged"] and
            sha(release / "打开与编辑.md") == item["guideSha"], "作品或操作说明有变动")
    pinned = signed(read("work", "pinned-work"), seal, "headless", "binary")
    grid = read("work", "work-grid")
    decoded = read("work", "decoded-cuts")
    reference = json.loads(evidence(RECORDS / "work42/proof/pinned-work.json", pinned["reference"]))
    require(pinned["pins"] == inventory["pins"] and pinned["frames"] == grid["frames"] == reference["frames"]
            and len(pinned["frames"]) == decoded["closest"] == 40 and not decoded["opposite"] and
            not decoded["unresolved"] and len(pinned["reverseCuts"]) == 20, "切点或依赖与基线不一致")
    probes = signed(read("work", "sample-comparison"), seal, sdk="archive")
    require(not probes["different"] and probes["totalCalls"] == 324 and probes["checked"] == 108 and
            probes["revision"] == inventory["revision"] == 18, "作品合成取样不符")
    change = signed(read("work", "cut-text"), seal, "headless")
    require(change["originalAndFinalSameValues"] and change["assetsUnchanged"] and
            [change[k+"Revision"] for k in ("desktop", "undo", "reopen", "externalEdit", "write",
                                          "finalReopen", "delivery")] == [19, 20, 20, 21, 22, 22, 18],
            "GUI、CUT、MCP 交叉编辑或撤销异常")
    view = signed(read("work", "edit-monitor-work"), seal, "headless", sdk=None)
    a, b, c = [step["observed"] for step in view["steps"]]
    require(view["actualWorkUnchanged"] and view["otherObserverUnchanged"] and
            view["unchangedExportFiles"] == len(inventory["all"]) and view["revision"] == inventory["revision"] and
            c == view["both"] and not c["silent"] and a["silent"] and a["image"] == c["image"] and
            b["image"] != c["image"] and b["pcm"] == c["pcm"], "实际作品临时屏蔽泄漏")
    runs = signed(read("work", "work-instances"), seal, desktop=None)
    require([t["zeroBudget"] for t in runs["trials"]] == [False, True], "实例预算对照不完整")
    a, b = [[(r["t"], r["audio"], r["image"]) for r in t["timings"]] for t in runs["trials"]]
    require(len(a) == 21 and a == b, "跨空间音画摘要不符")
    snapshots = runs["trials"][0]["snapshots"]
    require(snapshots["beforeTrim"]["resources"]["knownBytes"] == sum(runs["sourceBytes"]) and
            not snapshots["trim"]["resources"]["bytes"], "媒体存储计量不符")
    frames = [snapshots[k]["resources"]["cache"] for k in
              ("holdingFrames", "holdingFramesAfterTrim", "holdingOneFrame", "allClosed")]
    require(frames[0]["outputBytes"] == frames[1]["outputBytes"] == 2 * frames[2]["outputBytes"] > 0
            and not frames[3]["outputBytes"], "已交付的帧提前失效或没有回收")
    require(item["pressureReplays"] == 8 and item["pressureRecomputations"] == 4, "作品压力复核缺项")
    for t in runs["trials"]:
        stats = t["pressureFrames"]
        require(stats["replays"] == 4 and stats["recomputations"] == 2, "作品帧重读和重算次数不符")
        loaded, warning, critical, built, end = (t["snapshots"][k]["resources"] for k in (
            "pressureLoaded", "warning", "critical", "pressureRecomputed", "pressureClosed"))
        require(warning["idle"] == loaded["idle"] and not critical["idle"] and
                not critical["cache"]["tableBytes"] and critical["cache"]["outputBytes"] > 0 and
                built["cache"]["tableBytes"] > 0 and not end["bytes"] and not end["cache"]["currentBytes"]
                and not end["cache"]["outputBytes"], "作品压力期间在途帧、回收或重算不符")
    panels = read("work", "work-resources")
    require(panels["desktop"] == seal["binary"] and panels["revision"] == 18 and
            {s["style"] for s in panels["passes"]} == {"dark", "light"} and
            all(s["viewUnchanged"] and s["stageRestored"] and s["after"]["device"]["state"] == "closed" and
                s["warning"]["pressure"]["lastLevel"] == "warning" and s["warning"]["idle"] == s["before"]["idle"] == 2 and
                not s["after"]["idle"] for s in panels["passes"]), "作品回收后视图或设备不符")
    cancellations = {}
    for p in panels["passes"]:
        shots = ("full", "listing", "memory", "shrunk", "empty")
        require(len(p["shots"]) == len(shots), "任务页截图不完整")
        for key, digest in zip(shots, p["shots"]):
            evidence(directory("work") / f"work-resources-{p['style']}-{key}.png", digest)
        cancellations[p["style"]] = p["warning"]["cancelled"]
        counters = [p["visible"][0]["counters"], p["warningCounters"], p["visible"][1]["counters"]]
        for stage, caption in zip(("before", "warning", "after"), counters):
            snapshot = p[stage]
            for label, field in (("累计申请", "requests"), ("创建", "creates"), ("复用", "hits"), ("释放", "destroys")):
                require(re.findall(label + r"\s+(\d+)", caption) == [str(snapshot[field])], f"任务页计量不符 {stage}/{field}")
            expected = [str(snapshot["cancelled"])] if snapshot["cancelled"] else []
            require(re.findall(r"取消申请\s+(\d+)\s*次", caption) == expected, "任务页取消申请计量不符")
    require({v > 0 for v in cancellations.values()} == {False, True}, "任务页缺少有取消或无取消的对照")
    return dict(path=item["environment"], cuts=item["cuts"], calls=probes["totalCalls"], checks=probes["checked"],
                cancelled=cancellations)


def comparison(seal):
    data = read("main", "compare-instances")
    trials = data["trials"]
    old = previous()
    require(Counter(t["treatment"] for t in trials) == {"previous": 6, "private": 6, "shared": 6} and
            data["samples"] == 180 and len({(r["image"], r["audio"]) for t in trials for r in t["observations"]}) == 1,
            "签名版实例对照缺测或音画改变")
    for t in trials:
        expected = old if t["treatment"] == "previous" else seal
        require(Counter(r["phase"] for r in t["observations"]) == {"first": 1, "peer": 1, "repeat": 4, "reopen": 4}
                and t["memory"]["two"]["physical"] > 0 and
                all(t["product"][k] == expected[k] for k in ("headless", "compiler", "archive", "version")),
                "对照程序、测量次数或进程计费错误")
    for mode in ("previous", "private", "shared"):
        select = [t for t in trials if t["treatment"] == mode]
        timing = {k: median(r["ms"] for t in select for r in t["observations"] if r["phase"] == k)
                  for k in ("first", "peer", "repeat", "reopen")}
        physical = {k: median(t["memory"][k]["physical"] for t in select) for k in select[0]["memory"]}
        require(timing == data["medianMs"][mode] and physical == data["medianPhysicalBytes"][mode],
                "汇总中位数与原始测量不同 " + mode)
    busy = sum(bool(x["build"] or x["otherEditors"]) for t in trials for x in t["background"])
    return dict(samples=data["samples"], busySamples=busy, medianMs=data["medianMs"],
                physicalBytes=data["medianPhysicalBytes"])


def monitor(seal):
    audio = read("final", "monitoring")
    recipient = audio["recipient"]
    require(set(audio["wav"].values()) == {recipient["wav"]} and audio["cut"]["originalRestored"] and
            audio["explicitOutput"]["wav"] != recipient["wav"], "监听写入作品")
    for name in ("mix", "tracks"):
        streams = audio["streams"][name]
        require(streams["closedView"]["error"] == "MissingView", "视图失效未停止监听")
        for actual in (streams["left"], streams["right"], streams["work"], audio["gui"][name]["device"]):
            require(actual["callbacks"] and actual["outputFrames"] and not actual["underruns"] and
                    not actual["missingFrames"] and actual["checksum"] == actual["referenceChecksum"],
                    "设备回调验收失败 " + name)
    video = read("final", "visibility/visibility")
    require(set(video["views"]) == set(video["windows"]) == {"canvas", "space", "puppet", "rig"} and
            all(v["hiddenFront"] != v["full"] for v in video["views"].values()) and
            video["controls"]["clearedAfterDelete"] == "", "显示开关或对象引用验证不完整")
    edit = signed(read("extra", "edit-monitor"), seal)
    masked, restored = (edit["gui"][k]["pixels"] for k in ("masked", "restored"))
    require(edit["unchangedFiles"] == 13 and masked["a"] == restored["a"] > 0 and
            masked["b"] == 0 < restored["b"] and edit["full"]["wav"] == edit["work"]["wav"] and
            len({edit[k]["wav"] for k in ("author", "check", "work")}) == 3, "两视图的剪辑屏蔽不独立")
    streams = dict(edit["streams"], gui=edit["gui"]["device"])
    require(len(streams) == 5 and all(s["callbacks"] and s["outputFrames"] and
            not s["underruns"] and not s["missingFrames"] and s["checksum"] == s["referenceChecksum"]
            for s in streams.values()) and all(streams[k]["switches"] == 1 and streams[k]["firstBlendFrames"] == 256
            for k in ("author", "restore")), "剪辑监听设备取样或切换错误")
    follow = read("extra", "follow")
    require(follow["desktop"] == seal["binary"] and len(follow["choices"]) == 2 and
            abs(follow["final"] - (2 + 2 * (follow["stopped"] - 10))) < 1e-8, "跟随和引用位置漂移")
    page = read("extra", "page/results")
    require(page["gui"] == seal["binary"] and len(page["trials"]) == 6 and
            all(abs(r["first"] + 10 * r["fraction"] - r["picked"]) < 1e-8 for r in page["trials"].values()),
            "播放与波形取景不一致")
    serial = signed(read("extra", "audio34"), seal, "headless")
    require(serial["checked_device_streams"] == 6 and serial["simultaneous_streams_during_stalls"] == 4 and
            not serial["missing_frames"] and serial["slow_edit_to_callback_ns"] >= 120_000_000, "多窗口试听缺证")
    parallel = signed(read("async", "parallel-all"), seal, sdk=None)
    require(parallel["runtime"] == seal["compiler"] and parallel["reopened"] and len(parallel["records"]) == 10
            and all(r["start_ns"] <= r["sent_ns"] < r["received_ns"] <= r["edit_ns"] < r["first_new_sample_ns"]
                    < r["end_ns"] and not r["missing_frames"] and not r["underruns"]
                    for r in parallel["records"]), "并发编辑、读回或试听等待未完成")
    return dict(checked=serial["checked_device_streams"], concurrent=serial["simultaneous_streams_during_stalls"])


def startup(seal):
    concurrent = signed(read("async", "playback-concurrency"), seal, sdk=None)
    empty, quick = concurrent["zeroContent"], concurrent["waitReadyFalse"]
    require(concurrent["frozen"] and concurrent["runtime"] == seal["compiler"] and
            empty["phase"] == "playing" and empty["t"] > 0 and not empty["peak"] and empty["firstSignalNs"] is None,
            "静音内容未按实际消费推进")
    require(0 < quick["acceptedNs"] and quick["stoppedAtNs"] < min(concurrent["end_ns"]) and
            all(r["phase"] == "stopped" and not r["callbacks"] and not r["outputFrames"] and not r["t"]
                for r in (quick["cancelled"], concurrent["isolated"]["stopped"])), "准备期间停止仍有输出")
    ui = concurrent["preparingUI"]
    require(not ui["time"] and not ui["audio"]["output_frames"] and not ui["audio"]["callbacks"] and
            ui["cancel"]["available"] and ui["cancel"]["label"] == "取消", "准备时不能取消或桌面推进了时间")
    evidence(directory("async") / ui["path"], ui["sha256"])
    starts = read("audio", "workspace/startup")
    require(starts[0] == read("audio", "workspace/playback") and
            [r["liveSeconds"] for r in starts] == [.3, .9] * 4, "短试听和长试听未成对完成")
    for row in starts:
        dev, a = row["device"], row["audio"]
        require(2.05 < row["time"] < 3.5 and row["callbacks"] == a["callbacks"] > 0 and
                not row["underruns"] and not a["missing_frames"] and not a["underruns"] and
                0 < a["first_block_ns"] <= a["device_attached_ns"] <= a["first_callback_ns"] <= a["stopped_ns"] and
                dev["generation"] == a["device_generation"] and
                dev["requestedNs"] + dev["startedNs"] <= a["started_ns"] + a["device_attached_ns"],
                "桌面试听缺少有效回调或挂接时机不正确")
    return dict(acceptedNs=quick["acceptedNs"], stopNs=concurrent["isolated"]["elapsedNs"],
                firstCallbackNs=[r["audio"]["first_callback_ns"] for r in starts])


def prewarm(seal):
    probe = signed(read("audio", "prepare"), seal, "headless")
    offline, output = probe["offline"], probe["prewarm"]
    device = output["device"]
    require(probe["passed"] and probe["idleSeconds"] == 40 and probe["runtime"] == seal["compiler"] and
            not probe["empty"]["generation"] and probe["script"] == sha(ROOT / "tests/system/playback/prepare.py") and
            min(output["gapNs"], offline["gapNs"]) >= 40_000_000_000 and
            not offline["device"]["generation"] and len(offline["roundtripNs"]) == 2 and
            device["generation"] == device["starts"] == 1 and not device["streams"] and device["callbacks"] > 0,
            "首次计算与设备启动没有分开测")
    cold, reuse, rebuilt = (probe["decoder"][k] for k in ("cold", "reused", "rebuilt"))
    require(reuse["hits"] == cold["hits"] + 1 and reuse["creates"] == cold["creates"] == rebuilt["creates"] - 1,
            "独立音频游标未复用索引或释放后没有重建")
    return dict(firstBlockMcpNs=offline["roundtripNs"], deviceNs=device["startedNs"], inputs=probe["inputs"])


def check_device_trial(record, seal, reference):
    signed(record, seal)
    require(record["runtime"] == seal["compiler"] and record["case"] == "all" and
            record["script"] == reference["script"] == sha(ROOT / "tests/system/playback/device_reuse.py") and
            not record["baseline"] and record["silent"] and record["rate"] == 48000 and
            record["inputs"] == reference["inputs"] and record["loadSettings"] == reference["loadSettings"] and
            record["rounds"] == 3 and record["idleSeconds"] == 40, "设备脚本、样本或负载不一致")
    require(record["passed"] and not record["failures"], f"设备专项失败或中断 {record['failures']}")
    trials = record["desktopTrials"]
    require([t["liveSeconds"] for t in trials] == [.3, .9] * 3 + [.3] and
            min(t["gapNs"] for t in trials[:2]) >= 40_000_000_000 and trials[-1]["sameProcess"],
            "冷机、连续开进程或同进程复播不齐")
    for i, trial in enumerate(trials):
        a = trial["audio"]
        require(.05 < trial["time"] < 1.5 and trial["callbacks"] == a["callbacks"] > 0 and
                not trial["underruns"] and not a["missing_frames"] and not a["underruns"] and
                a["output_frames"] == a["content_frame"] == round(trial["time"] * record["rate"]) and
                0 < a["first_callback_ns"] <= a["first_signal_ns"] < a["stopped_ns"] and
                trial["referenceChecksum"] == str(a["checksum"]), f"桌面第 {i+1} 次试听缺少有效回调或真实样本")
    life = record["lifecycle"]
    require([life[k]["streams"] for k in ("shared", "afterFailure", "remaining", "holding")] == [3, 2, 1, 0]
            and life["left"]["error"] == "MissingView" and life["releaseDelayNs"] >= 5_000_000_000 and
            life["automatic"]["state"] == life["last"]["state"] == "closed", "多流设备复用或回收不符")
    streams = [life[k] for k in ("cold", "replay-0", "replay-1", "replay-2", "left", "right", "work", "wake", "afterTrim")]
    def settings(data):
        return Counter((r["round"], r["audio"], r["renderers"], r["compilers"]) for r in data["loads"])
    require(len(record["loads"]) == 12 and settings(record) == settings(reference), "冷热试验负载组合不一致")
    for row in record["loads"]:
        require(len(row["streams"]) == row["audio"] == len(row["advancedFrames"]) and
                min(row["advancedFrames"]) >= .94 * record["rate"] and
                len(row["workers"]) == row["renderers"] + row["compilers"] and
                all(worker["count"] for worker in row["workers"]), "音频或并行负载不足")
        streams.extend(row["streams"])
    require(all(s["callbacks"] and s["outputFrames"] and not s["missingFrames"] and not s["underruns"] and
                s["referenceChecksum"] == s["checksum"] for s in streams), "流样本核验失败")


def device_summary(record):
    return dict(failures=record.get("failures", []), passed=record.get("passed", False),
                desktop=[{k: t["audio"][k] for k in ("first_callback_ns", "first_signal_ns", "stopped_ns",
                                                    "output_frames", "missing_frames", "checksum")}
                         for t in record.get("desktopTrials", [])])


def device(seal):
    # Compare like-for-like, without turning the previous failed run into a passing one.
    old_dir = RECORDS / "bench107/proof"
    origin = json.loads(evidence(old_dir / "device-comparison.json"))["current"]
    old = json.loads(evidence(old_dir / origin["source"], origin["sourceSHA256"]))
    signed(old, previous())
    paths = sorted(directory("audio").glob("device-all-current-*.json"))
    if not paths:
        raise FileNotFoundError("未找到设备实测 device-all-current-*.json")
    summary = dict(previous=device_summary(old), current={}, failures={})
    for path in paths:
        try:
            record = json.loads(evidence(path))
            summary["current"][path.name] = device_summary(record)
            check_device_trial(record, seal, old)
        except (ValueError, TypeError, KeyError, IndexError, AttributeError, OSError) as exc:
            summary["failures"][path.name] = str(exc)
    return summary


def author(seal):
    d = signed(read("blind", "segments"), seal, "headlessSha256", "desktopSha256", "sdkSha256")
    mock, session = d["mock"], d["isolated"]
    require(d["release"] == release.name and {"ct.gui", "ct.mcp"} <= set(d["services"]) and
            mock["nonTemporal"] and mock["rejectsTime"] and mock["unchanged"] and mock["hits"] == 1,
            "独立作者的无时间请求未通过模拟器和签名应用验证")
    table = mock["shrunkBytes"]
    require(session["initial"]["bytes"] == session["warning"]["bytes"] + table == session["reused"]["bytes"]
            and session["warning"]["shrunkBytes"] == table > 0 and not session["repeat"]["shrunkBytes"] and
            session["reused"]["hits"] == 1 and session["rebuilt"]["creates"] == 2 and
            not session["critical"]["bytes"] and not session["idle"]["bytes"], "独立插件重复收缩或重建异常")
    budgets = d["budgets"]
    require(budgets["0"]["state"]["rejected"] and budgets["1"]["state"]["failures"] and
            budgets["64"]["state"]["allocationDenied"], "独立插件未覆盖三种预算不足情况")
    samples = session["samples"] + [v["sample"] for v in budgets.values()]
    for key in ("desktop", "darkNarrow"):
        panel = d[key]
        small, rebuilt = panel["warning"], panel["reused"]
        require(rebuilt["creates"] == small["creates"] and rebuilt["bytes"] == small["bytes"] + table and
                rebuilt["hits"] == small["hits"] + 1 and not panel["idle"]["bytes"] and
                panel["revision"] == session["savedRevision"], f"独立插件桌面重开或复用异常 {key}")
        samples.append(panel["sample"])
    for s in samples:
        require(s["actual"] == s["expected"] and s["renders"] == 1 and not s["memoHits"], "独立插件输出异常")
    for name in ("segments-dark-warning", "segments-light-warning", "segments-idle"):
        evidence(directory("blind") / f"{name}.png")
    return dict(plugin=d["sha256"], samples=len(samples), bytesFreed=table)


CHECKS = {fn.__name__: fn for fn in (
    layout, package, distribution, editors, regression, pressure, prediction, diagnostics,
    heap, voice, observations, media, gpu, work, comparison, monitor, startup, prewarm, device, author,
)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", choices=CHECKS, nargs="+", metavar="GROUP",
                        help="只诊断选定项，不生成完整验收结果。可用组名为 " + " ".join(CHECKS))
    args = parser.parse_args()
    if not os.environ.get("CUTRANS_PROOF_DIR"):
        parser.error("请在托管任务内复核")
    groups = {}
    result = dict(build=build, scope="partial" if args.only else "all", groups=groups, records=records)
    selected = list(dict.fromkeys(args.only or CHECKS))
    for name in ["freeze", *selected]:
        try:
            if name == "freeze":
                require(build == 109, "该入口只复核构建 109")
                seal = verify()
                checks = {k: seal[k] for k in ("version", "headless", "binary", "compiler", "archive")}
            else:
                checks = CHECKS[name](seal)
            if checks.get("failures"):
                groups[name] = dict(status="failed", checks=checks, reason=str(checks["failures"]))
            else:
                groups[name] = dict(status="passed", checks=checks)
        except FileNotFoundError as exc:
            groups[name] = dict(status="missing", reason=str(exc))
        except (ValueError, TypeError, KeyError, IndexError, AttributeError, OSError, subprocess.CalledProcessError) as exc:
            groups[name] = dict(status="failed", reason=f"{type(exc).__name__} {exc}")
        group = groups[name]
        print(name, group["status"], group.get("reason", ""), flush=True)
        if name == "freeze" and group["status"] != "passed":
            break
    failed = [key for key, value in groups.items() if value["status"] != "passed"]
    result["unchecked"] = [k for k in CHECKS if k not in groups]
    result["verified"] = not args.only and not failed and not result["unchecked"]
    output = "partial" if args.only else ("verified" if result["verified"] else "incomplete")
    path = Path(os.environ["CUTRANS_PROOF_DIR"]) / (output + ".json")
    save(path, result)
    print(path, flush=True)
    return int(bool(failed))


if __name__ == "__main__":
    sys.exit(main())

