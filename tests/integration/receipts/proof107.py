"""Read back build 107 and its acceptance records under dev_task.py finish.

Release checks can also run alone with tests/release_layout.py. This report
requires the original development machine and its separate work and test data.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from freeze import build, files, release, require, save, sha, verify

RECORDS = ROOT / ".local/task-records"
proofs = {}


def read(task, name):
    path = RECORDS / (task + str(build)) / "proof" / (name + ".json")
    proofs[str(path.relative_to(RECORDS))] = sha(path)
    return json.loads(path.read_bytes())


def runtime(seal):
    require(not seal["acceptance"]["homeDevice"]["generation"] and
            not seal["acceptance"]["bareResources"]["requests"], "空首页或独立运行时提前创建资源")
    rebuilt = read("package", "standalone")
    for key in ("inputs", "source_tree", "app", "runtime", "sdk", "archive"):
        require(rebuilt[key] == seal[key], "独立重建不一致 " + key)
    require(not any(p.startswith(("plugins/", "sdk/", "examples/", "out/", "dev/"))
                    for p in seal["source_tree"]), "宿主输入含有外部开发目录")
    image = read("package", "image")
    require(image["mounted"] and image["app"] == seal["binary"] and image["packages"] == 0 and
            image["digest"] == sha(release.parent / image["name"]), "镜像与应用不同")
    standalone = read("package", "isolated")
    require(standalone["build"] == build and standalone["archive"] == seal["archive"] and standalone["files"] == len(seal["sdk"]) and
            set(standalone["tests"].values()) == {"identical"}, "独立 SDK 测试未通过")
    for name in ("main", "package"):
        cold = read(name, "offline")
        require(cold["binary"] == seal["binary"] and cold["compiler"] == seal["compiler"] and
                cold["appOnly"] and not cold["explicitRuntime"] and cold["missingEmbeddedRejected"]
                and cold["cold"] and cold["rebuilt"], "空机或断网复验不全")
    first = read("ship", "release-plugins")
    require(first["sdk"] == seal["archive"] and first["keptDist"] and
            first["repository"] == sha(release / "插件仓库/index.json") and
            first["factory"] == sha(release / "Plugins/index.json") and
            first["sources"] == sha(release / "Plugins/sources.json"), "发行源变动")
    require(first["packages"] == 116, "出厂清单数量")
    return dict(dmg=image["digest"], sdkFiles=standalone["files"], hostInputs=len(seal["source_tree"]),
                factory=first["factory"])


def distribution(seal):
    changes = read("deploy", "package-changes")
    require(changes["total"] == 117 and changes["changed"] == changes["llvmChanged"] == ["ct.decode"]
            and not changes["manifestChanged"] and not changes["attachmentsChanged"], "修订版变更包超出预期")
    deployed = read("deploy", "deployment")
    require(deployed["status"] == "complete" and deployed["verifiedAgainstRehearsal"] and
            deployed["user"]["receipts"] == 117 and deployed["unchangedOtherUserFiles"] and
            deployed["independent"] and not deployed["inventoryCode"], "日常模拟区切换失败")
    eq = read("deploy", "eq-flow")
    comp, audio, cache = eq["comparison"], eq["audio"], eq["offline"]
    require(eq["binary"] == seal["binary"] and eq["headless"] == seal["headless"] and
            eq["archive"] == seal["archive"] and sum(p["installed"] for p in eq["installs"]) == 20 and
            eq["update"]["plugin"] == "ct.fx.equalizer" and eq["update"]["installed"] == 1, "EQ 样本或更新不符")
    require(comp["sampleCount"] == 48000 and comp["dryIdentical"] and
            comp["expectedHalf"] == audio["newOffline"]["wet"] == audio["newAfterUpdate"]["wet"] and
            audio["oldOffline"]["wet"] == audio["first"]["wet"] and cache["serverStopped"] and
            not cache["afterRemoval"] and len(cache["regenerated"]) == cache["cacheEntriesBefore"] == 10,
            "离线重建或干湿声检查不符")
    gui = read("deploy", "gui-install/results")
    update = read("deploy", "plugin-update/results")
    require(gui["catalogueSize"] == 117 and len(gui["receipts"]) == 8 and
            gui["binary"] == update["binary"] == seal["binary"] and len(update["identicalCUT"]) == 3 and
            update["offline"]["serverStopped"], "桌面安装与重新打开")
    for name, changed in update["manifestChanged"].items():
        old, new = update["before"], update["after"]
        require(old["pins"][name] != new["pins"][name] and
                (old["manifests"][name] != new["manifests"][name]) == changed, "升级后的包身份 " + name)
    return dict(packages=gui["catalogueSize"], eqSamples=comp["sampleCount"], regenerated=len(cache["regenerated"]))


def editing(seal):
    head, desk, kit = (seal[k] for k in ("headless", "binary", "archive"))
    peers = read("deploy", "frontends")
    require((peers["host"], peers["desktop"], peers["sdk"]) == (head, desk, kit)
            and peers["rebuiltMcpMatchesRelease"] and set(peers["cases"]) == {"runtime", "services", "install", "mcp"}
            and all(not x["exit"] for x in peers["cases"].values()), "前端和入口服务复核缺项")
    views = read("version", "signed-views")
    require((views["headless"], views["binary"], views["archive"]) == (head, desk, kit)
            and len(views["tests"]) == 5 and all(not x["returncode"] for x in views["tests"].values()),
            "视图交接与加载场景不完整")
    examples = read("examples", "examples-signed")
    require(examples["archive"] == kit and examples["headless"] == head and
            examples["manifests"] == 182 and examples["installedAndReopened"] == 181 and
            [x["name"] for x in examples["declarationOnly"]] == ["test.pitch32"], "示例包安装与重开")
    parallel = read("extra", "parallel-all")
    require((parallel["host"], parallel["desktop"], parallel["runtime"]) == (head, desk, seal["compiler"])
            and parallel["reopened"] and parallel["disk_revision"] == 43 and parallel["connections"] == 4
            and len(parallel["records"]) == 10 and all(
                r["start_ns"] <= r["sent_ns"] < r["received_ns"] <= r["edit_ns"]
                < r["first_new_sample_ns"] < r["end_ns"] and not r["missing_frames"] and not r["underruns"]
                for r in parallel["records"]), "插件阻塞时并行操作、读回或新样本未完成")
    report = read("matrix", "factory-matrix")
    stats = report["summary"]
    require((report["binaries"]["host"], report["binaries"]["desktop"], report["sdk"]) == (head, desk, kit)
            and stats["desktopMatchesMCP"] and stats["noWrite"] and stats["packages"] == 116 and
            stats["compositions"] == 61 and stats["players"] == 7 and stats["editors"] == 31,
            "出厂包、入口核对或只读验证不完整")
    nav = read("nav", "navigation-matrix/matrix")["gui"]
    require(nav["space-return"]["time"] == 12.25 and nav["space-sync"]["time"] == 12.75 and
            all((nav[k]["time"], nav[k]["rulerFirst"], nav[k]["rulerSpan"]) == (12.375, 11.125, 5)
                for k in ("puppet-sync", "audio-sync")), "多层定位")
    observation = read("more", "observations")
    require(observation["host"] == head and observation["desktop"] == desk and
            observation["commits"] == dict(before=.25, gui=.75, mcp=.5, undo=.75, revision=5), "同一观察现场")
    require(read("more", "compute41")["unchangedFiles"] == 63, "计算与编辑器未隔离")
    return stats


def work(seal):
    record = read("work", "work-check")
    env = ROOT / record["environment"]
    inventory = read("work", "current-work")
    require(files(env) == inventory["all"] and len(inventory["all"]) == record["originalUnchanged"] == 47
            and sha(release / "打开与编辑.md") == record["guideSha"], "交付作品有变动")
    data = read("work", "pinned-work")
    grid = read("work", "work-grid")
    probes = read("work", "sample-comparison")
    decoded = read("work", "decoded-cuts")
    archive = RECORDS / "work42/proof/pinned-work.json"
    require(data["reference"] == sha(archive) and
            (data["headless"], data["binary"], data["sdk"]) == (seal["headless"], seal["binary"], seal["archive"])
            and data["pins"] == inventory["pins"] and len(inventory["pins"]) == 16 and
            data["frames"] == grid["frames"] == json.loads(archive.read_bytes())["frames"] and
            len(data["frames"]) == decoded["closest"] == 40 and not decoded["opposite"]
            and not decoded["unresolved"] and len(data["reverseCuts"]) == 20, "切点或依赖与基线不一致")
    require(not probes["different"] and len(probes["keys"]) == 9 and probes["totalCalls"] == 324
            and probes["checked"] == 108 and probes["revision"] == inventory["revision"] == 18, "合成取样")
    change = read("work", "cut-text")
    require(change["originalAndFinalSameValues"] and change["assetsUnchanged"] and
            [change[k+"Revision"] for k in ("desktop", "undo", "reopen", "externalEdit", "write",
                                          "finalReopen", "delivery")] == [19, 20, 20, 21, 22, 22, 18],
            "GUI、CUT、MCP 交叉编辑或撤销异常")
    view = read("work", "edit-monitor-work")
    a, b, c = [step["observed"] for step in view["steps"]]
    require(view["desktop"] == seal["binary"] and view["headless"] == seal["headless"]
            and view["actualWorkUnchanged"] and view["otherObserverUnchanged"]
            and view["unchangedExportFiles"] == len(inventory["all"]) and view["revision"] == 18
            and c == view["both"] and not c["silent"] and a["silent"] and a["image"] == c["image"]
            and b["image"] != c["image"] and b["pcm"] == c["pcm"], "实际作品临时屏蔽泄漏")
    runs = read("work", "work-instances")
    require(runs["host"] == seal["headless"] and runs["sdk"] == seal["archive"] and
            [t["zeroBudget"] for t in runs["trials"]] == [False, True], "作品缺少正常预算和禁用预算对照")
    def samples(trial):
        return [(row["t"], row["audio"], row["image"]) for row in trial["timings"]]
    a, b = map(samples, runs["trials"])
    require(len(a) == 21 and a == b, "跨空间的音画摘要不符")
    snapshots = runs["trials"][0]["snapshots"]
    charge = snapshots["beforeTrim"]["resources"]
    require(charge["managedBytes"] == 80 and charge["knownBytes"] == sum(runs["sourceBytes"])
            and not charge["estimatedBytes"] and charge["unknownCount"] == 2
            and not snapshots["trim"]["resources"]["bytes"], "媒体分配与外部存储归属不符")
    frames = [snapshots[k]["resources"]["cache"] for k in
              ("holdingFrames", "holdingFramesAfterTrim", "holdingOneFrame", "allClosed")]
    require(all(c["outputBytes"] == c["sharedBytes"] for c in frames) and
            frames[0]["outputBytes"] == frames[1]["outputBytes"] == 2 * frames[2]["outputBytes"] > 0
            and not frames[3]["outputBytes"], "保留帧和输出缓存归还异常")
    cross = read("work", "cross-build")
    for number, task in (("105", "works105"), ("106", "work106"), ("107", "work107")):
        original = RECORDS / task / "proof/work-instances.json"
        require(cross[number]["source"] == sha(original), "原作品测量已变动 " + number)
    restored = cross["106"]["default"]["beforeTrim"]["footprintBytes"] - snapshots["beforeTrim"]["process"]["footprintBytes"]
    require(restored > sum(runs["sourceBytes"]) * .8, "素材的重复物理计费未消除，请复核实测")
    panels = read("work", "work-resources")
    require(panels["desktop"] == seal["binary"] and panels["revision"] == 18 and
            {s["style"] for s in panels["passes"]} == {"dark", "light"} and
            all(s["viewUnchanged"] and s["stageRestored"] and s["before"]["idle"] == 2 and
                not s["before"]["device"]["streams"] and s["after"]["device"]["state"] == "closed" and
                not s["after"]["idle"] for s in panels["passes"]), "作品回收后视图或设备不符")
    return dict(path=record["environment"], cuts=record["cuts"], samples=probes["totalCalls"],
                checks=probes["checked"], revision=inventory["revision"])


def device_measurements(seal):
    initial = read("bench", "initial/diagnostic")
    failed = RECORDS / "bench107/proof/initial" / initial["source"]
    require(sha(failed) == initial["sourceSHA256"] and initial["failures"] == ["desktop/0"]
            and initial["checksum"] == initial["independentReference"] and
            initial["outputFrames"] < initial["requiredOverFrames"], "重负载短试听未保留原始记录")
    repeated = read("bench", "second/diagnostic")
    second = RECORDS / "bench107/proof/second" / repeated["source"]
    require(sha(second) == repeated["sourceSHA256"] and repeated["failures"] == ["desktop/0"]
            and not repeated["outputFrames"] and repeated["firstSignalNs"] is None
            and repeated["deviceReadyOffsetNs"] > repeated["stoppedNs"], "设备迟到的失败记录不完整")
    report = read("bench", "device-comparison")
    current = report["current"]
    require(report["sameInputs"] and
            (current["desktop"], current["host"], current["sdk"]) ==
            (seal["binary"], seal["headless"], seal["archive"]), "设备对照的程序或输入不一致")
    warm = read("bench", "warm/device-comparison")
    require(warm["passed"] and warm["sameInputs"], "连续重开设备对照未过")
    for directory, measurement, sides, idle in (
            ("", report, ("baseline", "current", "repeat105"), 40),
            ("warm/", warm, ("baseline", "current"), 0)):
        for side in sides:
            record = measurement[side]
            expected = report["baseline" if side == "repeat105" else side]
            source = RECORDS / "bench107/proof" / directory / record["source"]
            digest = sha(source)
            require(digest == record["sourceSHA256"], "设备原始数据已经变化")
            proofs[str(source.relative_to(RECORDS))] = digest
            raw = json.loads(source.read_bytes())
            require(raw["idleSeconds"] == idle and raw["inputs"] == current["inputs"] and
                    all(raw[k] == record[k] == expected[k] for k in ("desktop", "host", "sdk", "script")) and
                    raw["failures"] == record["failures"] and raw["passed"] == record["passed"],
                    "设备试次与记录不符 " + side)
            trials = record["desktopTrials"]
            require(len(trials) == len(raw["desktopTrials"]) == 7 and
                    [t["window"] for t in trials] == [.3, .9] * 3 + [.3], "设备窗口缺失")
            if not record["passed"]:
                first = trials[0]
                require(idle == 40 and record["failures"] == ["desktop/0"] and not first["frames"] and
                        first["firstSignalNs"] is None and
                        first["deviceStartedNs"] - first["devicePrewarmNs"] > first["stoppedNs"],
                        "另有未核实的设备失败 " + side)
            good = [t for t in trials if t["checksumOK"] and t["firstSignalNs"] is not None and
                    0 < t["firstSignalNs"] < t["stoppedNs"]]
            require(len(good) == len(trials) - len(record["failures"]), "设备信号与失败明细不符 " + side)
            if side != "repeat105":
                require(record["outputFrames"] > 0 and record["deviceChecksumStreams"] == 34 - len(record["failures"])
                        and all(r["rounds"] >= 3 and r["audio"] * r["rounds"] == r["matchingChecksum"]
                                for r in record["loads"]), "设备实信号对照不全 " + side)
    life = current["lifecycle"]
    require(life["streamCounts"] == [3, 2, 1, 0] and life["failedObserver"] == "MissingView" and
            life["releaseDelayNs"] >= 5_000_000_000 and life["lastReleaseCount"] > life["firstReleaseCount"]
            and not life["missingFrames"] and all(not r["missingFrames"] and not r["underruns"]
            for r in current["loads"]), "设备保温、复用和释放不符")
    return report


def parallel_audio(seal):
    serial = read("extra", "audio34")
    require((serial["headless"], serial["desktop"], serial["sdk"]) ==
            (seal["headless"], seal["binary"], seal["archive"]) and serial["checked_device_streams"] == 6 and
            serial["simultaneous_streams_during_stalls"] == 4 and not serial["missing_frames"]
            and serial["slow_edit_to_callback_ns"] >= 120_000_000, "多窗口试听、替换等待或慢渲染复核不完整")
    return serial["checked_device_streams"]


def combined(seal):
    joint = read("final", "joint-check")
    require(joint.get("status") != "incomplete", "系统回归未通过，详见 final107/proof/regression.json")
    require((joint["headless"], joint["desktop"], joint["sdk"]) ==
            (seal["headless"], seal["binary"], seal["archive"]), "联合验收程序不符")
    for name, digest in joint["reports"].items():
        require(sha(RECORDS / "final107/proof" / (name + ".json")) == digest, "报告已变化 " + name)
    latest = {r["case"]: r["returncode"] for r in joint["runs"]}
    require(len(latest) == 13 and not any(latest.values()) and len(joint["suites"]) == 36 and
            joint["effects"] == 33 and joint["toolCount"] == 96, "主回归未全部完成")
    pause = joint["timing"]["fiveSeconds"]
    require(joint["timing"]["underruns"] == 0 and pause["elapsed_ns"] >= 5_000_000_000 and
            pause["start_ns"] <= pause["sent_ns"] < pause["received_ns"] < pause["start_ns"] + pause["elapsed_ns"]
            and len(pause["streams"]) == 2 and all(
                s["frames"] >= 240000 and s["missing_frames"] == 0 and s["edit_to_callback_ns"] > 0
                for s in pause["streams"].values()), "桌面阻塞期间编辑或声音不连续")
    space = read("final", "workspace/playback")
    require(space["liveSeconds"] == .3 and 2.05 < space["time"] < 3.5 and space["callbacks"] > 0, "播放复测不符")
    starts = read("bench", "workspace/startup")
    require([r["liveSeconds"] for r in starts] == [.3, .9] * 4 and all(
            r["callbacks"] and not r["underruns"] and not r["audio"]["missing_frames"] and
            0 < r["audio"]["first_block_ns"] <= r["audio"]["device_attached_ns"] <=
            r["audio"]["first_callback_ns"] <= r["audio"]["stopped_ns"] for r in starts), "启动采样不完整")
    for row in starts:
        device, stream = row["device"], row["audio"]
        require(device["generation"] == stream["device_generation"] and
                device["requestedNs"] + device["startedNs"] <= stream["started_ns"] + stream["device_attached_ns"]
                and not device["error"] and not device["statusCode"], "不同代设备或端口提前启动")
    return dict(suites=len(joint["suites"]), cases=latest, tools=joint["toolCount"],
                failedAttempts=[r["case"] for r in joint["runs"] if r["returncode"]],
                startupSamplesNs=[r["audio"]["first_callback_ns"] for r in starts],
                parallelStreams=parallel_audio(seal),
                guiStall=pause)


def edit_monitor(seal):
    edit = read("extra", "edit-monitor")
    require((edit["host"], edit["desktop"], edit["sdk"]) ==
            (seal["headless"], seal["binary"], seal["archive"]) and
            all(sha(release / "Plugins" / (k + ".cti")) == digest for k, digest in edit["packages"].items()),
            "剪辑监听记录与发行不符")
    gui = edit["gui"]
    masked, restored = (gui[k]["pixels"] for k in ("masked", "restored"))
    require(edit["unchangedFiles"] == 13 and masked["a"] == restored["a"] > 0 and
            masked["b"] == 0 < restored["b"] and edit["full"]["wav"] == edit["work"]["wav"] and
            len({edit[k]["wav"] for k in ("author", "check", "work")}) == 3, "两视图的剪辑屏蔽不独立")
    streams = dict(edit["streams"], gui=gui["device"])
    require(len(streams) == 5 and all(s["callbacks"] and s["outputFrames"] and
            not s["underruns"] and not s["missingFrames"] and s["checksum"] == s["referenceChecksum"]
            for s in streams.values()) and all(streams[k]["switches"] == 1 and streams[k]["firstBlendFrames"] == 256
            for k in ("author", "restore")), "剪辑监听设备取样或切换错误")
    return sum(s["outputFrames"] for s in streams.values())


def monitoring(seal):
    audio = read("final", "monitoring")
    video = read("final", "visibility/visibility")
    check = audio["recipient"]
    require(set(audio["wav"].values()) == {check["wav"]} and audio["cut"]["originalRestored"] and
            audio["explicitOutput"]["wav"] != check["wav"] and check["stems"]["frames"] == 16453 and
            len(check["stems"]["files"]) == 2 and "ct.mixer.monitor" not in check["packages"], "作品声音和监听混淆")
    monitored_frames = 0
    for scene in ("mix", "tracks"):
        group = audio["streams"][scene]
        require(group["closedView"]["error"] == "MissingView", "视图失效未停止监听")
        for actual in (group["left"], group["right"], group["work"], audio["gui"][scene]["device"]):
            require(actual["callbacks"] > 0 and not actual["underruns"] and not actual["missingFrames"] and
                    actual["checksum"] == actual["referenceChecksum"], "设备回调丢帧或样本不一致 " + scene)
            monitored_frames += actual["outputFrames"]
    require(set(video["views"]) == set(video["windows"]) == {"canvas", "space", "puppet", "rig"} and
            all(v["hiddenFront"] != v["full"] for v in video["views"].values()) and
            video["controls"]["clearedAfterDelete"] == "", "显示开关或对象引用验证不完整")
    follow = read("extra", "follow")
    require(follow["desktop"] == seal["binary"] and len(follow["choices"]) == 2 and
            abs(follow["final"] - (2 + 2 * (follow["stopped"] - 10))) < 1e-8, "跟随和引用位置漂移")
    page = read("extra", "page/results")
    require(page["gui"] == seal["binary"] and len(page["trials"]) == 6 and
            all(abs(r["first"] + 10 * r["fraction"] - r["picked"]) < 1e-8 for r in page["trials"].values()),
            "播放与波形取景不一致")
    return dict(audio=check, visibility=sorted(video["windows"]), mapped=[follow["stopped"], follow["final"]],
                editFrames=edit_monitor(seal), mixAndTrackFrames=monitored_frames)


def instances(seal):
    bridge = read("gate", "bridge")
    require(bridge["abi"] == 45 and bridge["header"] == seal["sdk"]["api/Cutrans.h"] and
            bridge["bytes"] == 424 and bridge["ctOffsets"]["cancelled"] == 408 and
            bridge["ctOffsets"]["memory"] == 416 and bridge["memoryBytes"] == 40 and bridge["storageBytes"] == 16
            and bridge["sdk"] == seal["sdk"]["api/Cutrans.zig"] and bridge["runtime"] == seal["compiler"], "运行实例 ABI 不符")
    data = read("diag", "signed/runtime-resources")
    require(not data["dev"] and data["desktop"] == seal["binary"] and data["host"] == seal["headless"],
            "资源任务页未使用签名版")
    rt = data["runtime"]
    busy = rt["borrowed"]
    require(rt["creating"]["creatingBytes"] == busy["activeBytes"] == 2048 and
            busy["trimmed"] == 0 and busy["leases"] == 2 and busy["active"] == 1 and
            busy["scratch"]["managedBytes"] == 512 and busy["detached"]["managedBytes"] == 192 and
            rt["before"]["idle"] == rt["during"]["destroying"] == rt["trimmed"]["trimmed"] == 2 and
            rt["before"]["idleBytes"] == rt["during"]["destroyingBytes"] == 4096 and
            not rt["trimmed"]["bytes"] and not rt["trimmed"]["unknownCount"] and
            rt["afterUninstall"]["idle"] == 1 and rt["editedAndReadDuringDrop"] and
            rt["viewAndWorkUnchanged"] and rt["destructorEvents"].count("-") == 4 and
            rt["frontendEvents"] == "+>-", "实例回收或并发不正确")
    for state in ("before", "during", "trimmed"):
        step = rt[state]
        for name in ("scratch", "detached"):
            group = step[name]
            require(not (group["bytes"] or group["leaks"]) and group["allocations"] == group["releases"],
                    "调用与独立保活没有配对 " + state + "/" + name)
        n = step["idle"] + step["destroying"]
        require([step[k] for k in ("managedBytes", "knownBytes", "estimatedBytes", "unknownCount")]
                == [1024*n, 384*n, 640*n, n], "实例计量分项不全 " + state)
    for theme in ("light", "dark"):
        screen = data[theme]
        require(screen["revision"] == 1 and screen["before"]["idle"] == 1 and not screen["after"]["idle"],
                "实际任务页未正确回收 " + theme)
        for state in ("before", "after"):
            cache = screen[state]["cache"]
            require(cache["sharedBytes"] == cache["outputBytes"] == 16384 and
                    cache["currentBytes"] == cache["tableBytes"] + cache["inFlightBytes"], "帧与上游未复用 " + theme)
    media = read("media", "decode-instances")
    shared = media["shared"]
    require(media["host"] == seal["headless"] and not shared["unused"]["requests"] and
            shared["fourProjections"]["creates"] == 1 and shared["fourProjections"]["hits"] >= 3 and
            shared["differentBytes"]["creates"] == 2, "媒体索引未共享或串用")
    require(media["decoder"] == sha(release / "Plugins/ct.decode.cti"), "解码包与签名试验不一致")
    low, fit = media["oneByteShort"], media["exactFit"]
    index = shared["fourProjections"]
    require(index["managedBytes"] == 40 and index["bytes"] == index["knownBytes"] + 40 and
            index["unknownCount"] == 1 and not index["estimatedBytes"], "按需共享的外部存储计量不符")
    slices = read("media", "slices-large")
    require(slices["ranges"] == 152 and slices["inputReleases"] == slices["frameworkReleases"] == 1,
            "清理索引后仍借用的素材区间回收不正确")
    decodes = read("media", "decode-timing")
    require(decodes["host"] == seal["headless"] and decodes["decoder"] == media["decoder"]
            and len(decodes["rounds"]) == 6 and
            all(decodes["summary"][k]["count"] == 36 for k in ("shared", "private")),
            "解码器复用时的取图计时不完整")
    gpu_trials = read("gpu", "metal-compare")
    require(gpu_trials["pairs"] == 30 and gpu_trials["builds"]["107"]["host"] == seal["headless"] and
            gpu_trials["builds"]["105"]["host"] != seal["headless"], "Metal 跨版本对照不完整")
    require(low["budgetBytes"] + 1 == fit["budgetBytes"] == shared["fourProjections"]["bytes"] and
            low["samples"][-1]["failures"] == 4 and fit["samples"][-1]["evictions"] == 2 and
            shared["beforeTrim"]["unknownCount"] == 2 and shared["afterTrim"]["bytes"] == 0 and
            not media["private"]["closed"]["detached"]["bytes"], "视频预算临界点或末次归还不符")
    metal = read("gpu", "metal-chain")
    held, freed = (metal["simultaneous"][k] for k in ("protected", "released"))
    require((metal["host"], metal["desktop"]) == (seal["headless"], seal["binary"]) and
            (held["active"], held["leases"], held["detached"]["unknownCount"]) == (1, 2, 2) and
            freed["creates"] == freed["destroys"] == 3 and
            all(not freed[key] and not freed["detached"][key] for key in ("bytes", "unknownCount")) and
            all(v["n"] == 25 for v in metal["pluginElapsedMs"].values()), "真实 Metal 管线复用或释放不符")
    voices = read("voice", "voice-instances")
    dft = read("voice", "controlled-dft")
    reference = RECORDS / "voice106/proof/signed-cross.json"
    old = json.loads(reference.read_bytes())
    proofs[str(reference.relative_to(RECORDS))] = sha(reference)
    require(dft["observed"]["0,0"]["float32"] == dft["expected106"] and
            dft["observed"]["16,16"]["float32"] == dft["expected105"] and
            dft["observed"]["0,0"]["pcm"] == old["newHash"] == voices["takes"]["gsv.cold"]["pcm"] and
            dft["observed"]["16,16"]["pcm"] == old["oldHash"], "语音频谱的对齐对照缺失")
    events = {x["label"]: x for x in voices["events"]}
    takes = voices["takes"]
    require(voices["complete"] and voices["host"] == seal["headless"] and
            len(set(voices["bankPcm"].values())) == 2 and events["banks.unused"]["requests"] == 0 and
            events["banks.back"]["creates"] == events["banks.switch"]["creates"] == 2 and
            not events["banks.trim"]["idle"] and
            len({takes[k]["pcm"] for k in ("gsv.cold", "gsv.warm", "gsv.referenceBack", "gsv.rebuilt", "private.gsv")}) == 1
            and takes["gsv.reference"]["pcm"] != takes["gsv.cold"]["pcm"] and
            len({v["wordsAndTiming"] for v in voices["recognition"].values()}) == 1 and
            events["asr.cold"]["creates"] == events["asr.warm"]["creates"] and
            not events["asr.trim"]["bytes"] and not events["asr.trim"]["unknownCount"] and events["private.asr"]["rejected"] > 0,
            "声库、模型或清理重建结果不符")
    costs = read("voice", "voice-instance-cost")
    require(costs["host"] == seal["headless"] and costs["cancelToReleaseMs"] >= 0 and
            not costs["gsvExit"] and
            all(len(costs["pairs"][key]["milliseconds"][path]) == count
                for key, count in [("bank", 8), ("asr", 4), ("gsv", 4)]
                for path in ("rebuild", "reuse")) and
            len({v["pcm"] for v in costs["takes"].values()}) == 1 and
            len({v["wordsAndTiming"] for v in costs["recognition"].values()}) == 1,
            "交错测量缺样本或改变了声音、识别结果")
    for group in ("shared", "exclusive", "catalog"):
        report = read("samples", group + "/report")
        require(report["ok"] and (report["desktop"], report["host"]) == (seal["binary"], seal["headless"])
                and report["mcp"] and report["gui"], "旧任务在新接口的复验失败 " + group)
    stations = read("samples", "catalog/report")["shortBudget"]
    swapped = read("samples", "shared/report")["mcp"]
    require(stations["failures"] == 2 and stations["peakBytes"] == 8 and not stations["bytes"]
            and swapped["concurrentLeases"] == 2 and list(swapped["idleAfterRemoval"].values()) == [1, 1],
            "构造回滚或精确卸载未通过")
    trials = {}
    for name in ("blindpool", "blindgrowth", "blindframe", "blindkernel"):
        record = read(name, "report")
        require(record["ok"] and record["desktop"] == seal["binary"] and record["host"] == seal["headless"]
                and record["gui"] and record["mcp"], "独立作者证据不足 " + name)
        trials[name] = True
    pool = read("blindpool", "report")["mcp"]
    held = pool["concurrent"]
    require(held["both"]["leases"] == 2 and held["both"]["bytes"] == pool["perSheetBytes"] and
            [held[k]["trimmed"] for k in ("trimBoth", "trimOne", "reclaimed")] == [0, 0, 1] and
            not held["reclaimed"]["bytes"], "多个消费者的借用或最后归还错误")
    growth = read("blindgrowth", "report")["mcp"]
    partial = growth["partial"]
    require(partial["before"]["bytes"] == partial["rolledBack"]["bytes"] > 0 and
            not partial["rolledBack"]["scratch"]["bytes"] and not partial["exitCode"] and
            growth["cancellation"]["interrupted"]["err"] == "Superseded", "动态扩容回滚或取消失败")
    layers = read("blindframe", "report")["mcp"]
    amounts = [layers["resources"][k]["detached"]["bytes"]
               for k in ("trimmed", "lastReader", "copyOnly", "published")]
    require(amounts == [335128, 335128, 167564, 0] and
            layers["frames"]["three"]["stats"]["process"]["blocks"] == 1, "图像别名与副本未分开")
    kernel = read("blindkernel", "report")
    require(not kernel["kernelLinesChanged"] and len(kernel["mcp"]["matrix"]) == 8 and
            not kernel["mcp"]["trim"]["bytes"] and
            kernel["baseline"] == sha(RECORDS / "blindkernel106/proof/baseline.json"),
            "独立内核、首次冻结记录或复算结果不符")
    paired = read("blindkernel", "paired")
    require(paired["ok"] and paired["host"] == seal["headless"] and
            paired["baseline"] == kernel["baseline"] and paired["cti"] == kernel["cti"] and
            paired["pairCount"] == len(paired["pairs"]) == 8 and
            paired["report"] == sha(RECORDS / "blindkernel107/proof/report.json"),
            "独立内核交错复验与冻结记录不符")
    pages = read("main", "pool")
    require(all(pages[k]["result"] == pages["pooled"]["result"] and pages[k]["instances"]["hits"] == 2
                for k in ("empty", "void")), "无参池初始化失败")
    return dict(abi=bridge["abi"], independent=trials, released=rt["trimmed"]["trimmed"])


def allocation(seal):
    tests = read("cache", "cache")["executions"]
    require(len(tests) >= 5, "缺少缓存压力复验")
    for probe in tests:
        cases = probe["projections"]
        cold, parallel = [next(v for k, v in cases.items() if k.startswith(label))
                          for label in ("cold 4K", "parallel cache")]
        require(cold["transient_bytes"] == 3 * 3840 * 2160 * 4 and cold["refused"] == 1
                and parallel["hits"] == parallel["stores"] == 512, "在途图像或并发缓存计量不符")
    data = read("perf", "allocation")
    previous = data["products"]["44"]
    current = data["products"]["45"]
    require(previous["version"] == "Cutrans 0.44.0 (105)" and
            (current["headless"], current["compiler"], current["archive"]) ==
            (seal["headless"], seal["compiler"], seal["archive"]), "内存开销对照版本不一致")
    runs = data["trials"]
    require(len(runs) == 12 and len(data["footprint"]) == 18 and data["livePayload"] == 8 << 20,
            "内存或时间计量轮数不符")
    allocations = 0
    for index in range(6):
        pair = [r for r in runs if r["pair"] == index]
        require({r["abi"] for r in pair} == {44, 45} and len({r["energySha256"] for r in pair}) == 1,
                "两版数值不一致")
        for t in pair:
            require(len(t["sample"]) == 11 and all(s["n"] == 1056 for s in t["sample"].values())
                    and t["final"]["creates"] == t["final"]["destroys"] == 2, "计时样本或释放缺失")
            if t["abi"] != 45:
                continue
            start, end = t["before"], t["after"]
            scratch = end["scratch"]
            require(scratch["allocations"] == scratch["releases"] and
                    not any(scratch[k] for k in ("leaks", "denied", "bytes")) and not t["final"]["managedBytes"]
                    and end["hits"] - start["hits"] == 1056, "临时内存泄漏或实例复用未发生")
            allocations += scratch["allocations"] - start["scratch"]["allocations"]
    require(allocations == 1691712, "实际申请次数变动，需核查基准")
    return dict(allocations=allocations, operation=data["operation"], memory=data["medianDeltaBytes"])


def compare_instances(seal):
    comparison = read("main", "compare-instances")
    parallel = read("main", "parallel-instances")
    require(parallel["samples"] == comparison["samples"] and
            len({(r["image"], r["audio"]) for report in (comparison, parallel)
                 for t in report["trials"] for r in t["observations"]}) == 1, "不同负载下作品输出改变")
    require(all(not x["build"] and not x["otherEditors"] for t in comparison["trials"] for x in t["background"]),
            "独立复验期间采到其他编辑程序或编译活动")
    trials = comparison["trials"]
    require(comparison["samples"] == 180 and len(trials) == 18 and
            len({(r["image"], r["audio"]) for t in trials for r in t["observations"]}) == 1,
            "两版的实际音画不一致")
    for mode in ("previous", "private", "shared"):
        group = [t for t in trials if t["treatment"] == mode]
        require(len(group) == 6 and all(len(t["observations"]) == 10 and
                t["memory"]["two"]["physical"] > 0 and
                (t["product"]["version"] == "Cutrans 0.44.0 (105)" if mode == "previous" else
                 t["product"]["headless"] == seal["headless"] and t["product"]["archive"] == seal["archive"])
                for t in group), "对照版本或测量次数错误 " + mode)
    return comparison["medianMs"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scope", choices=("all", "resources"), default="all",
                        help="resources 只核对运行资源与主回归，未验收的设备专项保留独立任务")
    args = parser.parse_args()
    require(build == 107, "请用当前构建的报告")
    seal = verify()
    for test, arg in (("release_layout.py", "--compare-sources"), ("tooling/source_layout.py", "--delivery")):
        subprocess.run([sys.executable, "-B", ROOT / "tests" / test, arg], check=True)
    result = dict(version=seal["version"], runtime=runtime(seal), distribution=distribution(seal),
                  editing=editing(seal), instances=instances(seal), work=work(seal), monitoring=monitoring(seal))
    history = read("final", "regression")
    require(history["inputs"]["binary"] == seal["binary"] and
            history["inputs"]["plugins"] == result["runtime"]["factory"], "系统回归版本不符")
    latest = {r["case"]: r["returncode"] for r in history["runs"]}
    if any(latest.values()) or len(latest) != 13 or read("final", "joint-check").get("status") == "incomplete":
        result.update(status="incomplete", latest=latest, attempts=len(history["runs"]),
                      lastPlayback=read("final", "workspace/playback"),
                      stall=read("final", "stall-all")["gui"]["stalls"][-1], records=proofs)
        save(Path(os.environ["CUTRANS_PROOF_DIR"]) / "incomplete.json", result)
        raise SystemExit("系统回归未通过，已分别保存核对结果和未通过项。请看 incomplete.json")
    result["combined"] = combined(seal)
    result["allocation"] = allocation(seal)
    result["comparison"] = compare_instances(seal)
    devices = device_measurements(seal)
    result["deviceFailures"] = devices["current"]["failures"]
    result["records"] = proofs
    if args.scope == "resources":
        result.update(scope="resources", excluded=["bench107/first-cold-window"])
        save(Path(os.environ["CUTRANS_PROOF_DIR"]) / "resources.json", result)
        print("运行资源、分发与主回归通过，复核", len(proofs), "份记录。设备冷启动专项另行验收。")
        return
    result["combined"]["additionalTests"] = devices
    if not devices["passed"] or not devices["current"]["passed"] or result["deviceFailures"]:
        result.update(status="incomplete", deviceError="设备冷启动专项未通过")
        save(Path(os.environ["CUTRANS_PROOF_DIR"]) / "incomplete.json", result)
        raise SystemExit("设备对照未通过 " + str(result["deviceFailures"]) +
                         "，请检查 bench107/proof/device-comparison.json")
    save(Path(os.environ["CUTRANS_PROOF_DIR"]) / "verified.json", result)
    print("构建 107 核对完成，复核", len(proofs), "份记录")


if __name__ == "__main__":
    main()
