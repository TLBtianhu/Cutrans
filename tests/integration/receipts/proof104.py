"""Read back build 104 and its acceptance records under dev_task.py finish.

Release checks can also run alone with tests/release_layout.py. This report
requires the original development machine and its separate work and test data.
"""
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))
from freeze import build, files, release, require, save, sha, verify

RECORDS = ROOT / ".local/task-records"
proofs = {}


def read(task, name):
    path = RECORDS / (task + "104") / "proof" / (name + ".json")
    proofs[str(path.relative_to(RECORDS))] = sha(path)
    return json.loads(path.read_bytes())


def runtime(seal):
    rebuilt = read("package", "standalone")
    for key in ("inputs", "source_tree", "app", "runtime", "sdk", "archive"):
        require(rebuilt[key] == seal[key], "独立重建不一致 " + key)
    require(not any(p.startswith(("plugins/", "sdk/", "examples/", "out/", "dev/"))
                    for p in seal["source_tree"]), "宿主输入含有外部开发目录")
    image = read("package", "image")
    require(image["mounted"] and image["app"] == seal["binary"] and image["packages"] == 0 and
            image["digest"] == sha(release.parent / image["name"]), "镜像与应用不同")
    standalone = read("sdk", "isolated")
    require(standalone["build"] == build and standalone["files"] == len(seal["sdk"]) and
            set(standalone["tests"].values()) == {"identical"}, "作者 SDK 验证不全")
    for name in ("base", "package"):
        cold = read(name, "offline")
        require(cold["binary"] == seal["binary"] and cold["compiler"] == seal["compiler"] and
                cold["appOnly"] and not cold["explicitRuntime"] and cold["missingEmbeddedRejected"]
                and cold["cold"] and cold["rebuilt"], "空机或断网复验不全")
    first = read("plugins", "release-plugins")
    require(first["sdk"] == seal["archive"] and first["keptDist"] and
            first["repository"] == sha(release / "插件仓库/index.json") and
            first["factory"] == sha(release / "Plugins/index.json") and
            first["sources"] == sha(release / "Plugins/sources.json"), "发行源变动")
    require(first["packages"] == 116, "出厂清单数量")
    return dict(dmg=image["digest"], sdkFiles=standalone["files"], hostInputs=len(seal["source_tree"]),
                factory=first["factory"])


def distribution(seal):
    eq = read("flow", "eq-flow")
    comp, audio, cache = eq["comparison"], eq["audio"], eq["offline"]
    require(eq["binary"] == seal["binary"] and eq["headless"] == seal["headless"] and
            eq["archive"] == seal["archive"] and sum(p["installed"] for p in eq["installs"]) == 20 and
            eq["update"]["plugin"] == "ct.fx.equalizer" and eq["update"]["installed"] == 1, "EQ 样本或更新不符")
    require(comp["sampleCount"] == 48000 and comp["dryIdentical"] and
            comp["expectedHalf"] == audio["newOffline"]["wet"] == audio["newAfterUpdate"]["wet"] and
            audio["oldOffline"]["wet"] == audio["first"]["wet"] and cache["serverStopped"] and
            not cache["afterRemoval"] and len(cache["regenerated"]) == cache["cacheEntriesBefore"] == 10,
            "离线重建或干湿声检查不符")
    gui = read("flow", "gui-install/results")
    update = read("flow", "plugin-update/results")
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
    path = read("studio", "follow-path")
    require(path["runtime"] == seal["compiler"] and path["fixtures"] == release.name and
            len(path["cases"]) == len(path["results"]) == 9 and
            path["results"]["audio"]["outcomes"][:2] == [.5, 12.5], "多层跟随定位不符")
    gui = read("gui", "verified")
    require(gui["binary"] == desk and gui["widths"] == [748, 840, 1180] and
            len(gui["cti"]) == 16 and all(sha(release / "Plugins" / (k + ".cti")) == digest
            for k, digest in gui["cti"].items()) and not gui["audio"]["desktop"]["underruns"] and
            gui["audio"]["desktop"]["dryPeak"] > gui["audio"]["desktop"]["wetPeak"] > 0,
            "编辑器播放声明与桌面输出不符")
    layouts = read("layout", "independent-sdk")
    grid = read("layout", "cue-grid")
    require(layouts["sdkFiles"] == len(seal["sdk"]) and len(layouts["packages"]) == 4 and
            all(p["matchesRelease"] and p["sha256"] == sha(release / "Plugins" / (k + ".cti"))
                for k, p in layouts["packages"].items()) and
            grid["desktopHost"] == desk and len(grid["headers"]) == 15 and grid["maxRows"] == 2048,
            "公共控件或独立编辑器重建不符")
    tooling = read("tools", "tooling")
    require(tooling["count"] == len(set(tooling["passed"])) == 52, "开发工具测试不完整")
    inventory = read("tools", "inventory")
    require(inventory["current"] == str(release.relative_to(ROOT)) and not inventory["issues"] and
            len(inventory["artifacts"]) == 6, "活动目录依赖未核实")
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
    require(read("flow", "delivery")["handoff"]["revision"] == 18, "独立重开验收")
    view = read("work", "edit-monitor-work")
    a, b, c = [step["observed"] for step in view["steps"]]
    require(view["desktop"] == seal["binary"] and view["headless"] == seal["headless"]
            and view["actualWorkUnchanged"] and view["otherObserverUnchanged"]
            and view["unchangedExportFiles"] == len(inventory["all"]) and view["revision"] == 18
            and c == view["both"] and not c["silent"] and a["silent"] and a["image"] == c["image"]
            and b["image"] != c["image"] and b["pcm"] == c["pcm"], "实际作品临时屏蔽泄漏")
    return dict(path=record["environment"], cuts=record["cuts"], samples=probes["totalCalls"],
                checks=probes["checked"], revision=inventory["revision"])


def startup_observations(seal):
    # Keep stopped trials separate. A missing timestamp cannot serve as a
    # zero-latency observation or as evidence that the driver returned an error.
    interrupted = [read("final", f.stem) for f in
                   sorted((RECORDS / "final104/proof").glob("startup-interrupted*.json"))]
    spaced = []
    for name in ("workspace/idle-initial", "workspace/idle"):
        group = read("cold", name)
        require([r["liveSeconds"] for r in group] == [.3, .9, .9, .3, .9, .3] and
                all(r["gapBeforeLaunch"] >= 40 for r in group[2::2]), "间隔启动记录不全")
        spaced.extend(group)
    timings = []
    for row in interrupted + spaced:
        a = row["audio"]
        require(a["first_block_ns"] <= a["device_start_ns"] < a["stopped_ns"] and
                a["callbacks"] == row["callbacks"] and not a["missing_frames"] and not a["underruns"],
                "启动事件或计量不一致")
        if a["callbacks"]:
            require(a["device_start_ns"] <= a["first_callback_ns"] <= a["stopped_ns"] and
                    a["device_started_ns"] is not None and row["time"] > row["start"],
                    "设备回调记录与桌面播放进度不符")
        else:
            require(row["liveSeconds"] == .3 and a["first_callback_ns"] is None and
                    row["time"] == row["start"] and a["output_frames"] == 0,
                    "停止前无设备取样却推进了作品时钟")
        timings.append(dict(live=row["liveSeconds"], gap=row.get("gapBeforeLaunch"),
                            firstCallbackNs=a["first_callback_ns"], stoppedNs=a["stopped_ns"]))
    reference = read("active", "active-output")
    first, last = reference["before"], reference["after"]
    control = reference["desktopSample"]
    require(reference["condition"] == "independent-muted-output" and reference["returncode"] == 0 and
            reference["desktop"] == seal["binary"] and reference["headless"] == seal["headless"] and
            first["playing"] and first["silent"] and first["peak"] > 0 and
            last["outputFrames"] > first["outputFrames"] > 0 and last["silent"] and
            not last["underruns"] and not last["missingFrames"] and control["liveSeconds"] == .3 and
            control["callbacks"] > 0 and not control["underruns"] and
            control == read("active", "workspace/playback"), "独立播放中的启动对照不完整")
    return dict(trials=timings, stoppedBeforeFirstCallback=sum(t["firstCallbackNs"] is None for t in timings),
                withAnotherStreamNs=control["audio"]["first_callback_ns"], otherStreamFrames=last["outputFrames"])


def combined(seal):
    joint = read("final", "joint-check")
    require(joint.get("status") != "incomplete", "系统回归未通过，详见 final104/proof/regression.json")
    require((joint["headless"], joint["desktop"], joint["sdk"]) ==
            (seal["headless"], seal["binary"], seal["archive"]), "联合验收程序不符")
    for name, digest in joint["reports"].items():
        require(sha(RECORDS / "final104/proof" / (name + ".json")) == digest, "报告已变化 " + name)
    latest = {r["case"]: r["returncode"] for r in joint["runs"]}
    require(len(latest) == 13 and not any(latest.values()) and len(joint["suites"]) == 36 and
            joint["effects"] == 33 and joint["toolCount"] == 94, "主回归未全部完成")
    pause = joint["timing"]["fiveSeconds"]
    require(joint["timing"]["underruns"] == 0 and pause["elapsed_ns"] >= 5_000_000_000 and
            pause["start_ns"] <= pause["sent_ns"] < pause["received_ns"] < pause["start_ns"] + pause["elapsed_ns"]
            and len(pause["streams"]) == 2 and all(
                s["frames"] >= 240000 and s["missing_frames"] == 0 and s["edit_to_callback_ns"] > 0
                for s in pause["streams"].values()), "桌面阻塞期间编辑或声音不连续")
    space = read("final", "workspace/playback")
    require(space["liveSeconds"] == .3 and 2.05 < space["time"] < 3.5 and space["callbacks"] > 0, "播放复测不符")
    starts = read("onset", "workspace/startup")
    require([r["liveSeconds"] for r in starts] == [.3, .9] * 4 and all(
            r["callbacks"] and not r["underruns"] and not r["audio"]["missing_frames"] and
            0 < r["audio"]["first_block_ns"] <= r["audio"]["device_start_ns"] <=
            r["audio"]["first_callback_ns"] <= r["audio"]["stopped_ns"] for r in starts), "启动采样不完整")
    return dict(suites=len(joint["suites"]), cases=latest, tools=joint["toolCount"],
                failedAttempts=[r["case"] for r in joint["runs"] if r["returncode"]],
                startupSamplesNs=[r["audio"]["first_callback_ns"] for r in starts],
                additionalTests=startup_observations(seal),
                guiStall=pause)


def edit_monitor(seal):
    edit = read("tests", "edit-monitor")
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
    follow = read("follow", "follow")
    require(follow["desktop"] == seal["binary"] and len(follow["choices"]) == 2 and
            abs(follow["final"] - (2 + 2 * (follow["stopped"] - 10))) < 1e-8, "跟随和引用位置漂移")
    page = read("follow", "page/results")
    require(page["gui"] == seal["binary"] and len(page["trials"]) == 6 and
            all(abs(r["first"] + 10 * r["fraction"] - r["picked"]) < 1e-8 for r in page["trials"].values()),
            "播放与波形取景不一致")
    return dict(audio=check, visibility=sorted(video["windows"]), mapped=[follow["stopped"], follow["final"]],
                editFrames=edit_monitor(seal), mixAndTrackFrames=monitored_frames)


def main():
    require(build == 104, "请用当前构建的报告")
    seal = verify()
    for test, arg in (("release_layout.py", "--compare-sources"), ("tooling/source_layout.py", "--delivery")):
        subprocess.run([sys.executable, "-B", ROOT / "tests" / test, arg], check=True)
    result = dict(version=seal["version"], runtime=runtime(seal), distribution=distribution(seal),
                  editing=editing(seal), work=work(seal), monitoring=monitoring(seal))
    history = read("final", "regression")
    require(history["inputs"]["binary"] == seal["binary"] and
            history["inputs"]["plugins"] == result["runtime"]["factory"], "系统回归版本不符")
    latest = {r["case"]: r["returncode"] for r in history["runs"]}
    if any(latest.values()) or len(latest) != 13 or read("final", "joint-check").get("status") == "incomplete":
        result.update(status="incomplete", latest=latest, attempts=len(history["runs"]),
                      startup=startup_observations(seal), lastPlayback=read("final", "workspace/playback"),
                      stall=read("final", "stall-all")["gui"]["stalls"][-1], records=proofs)
        save(Path(os.environ["CUTRANS_PROOF_DIR"]) / "incomplete.json", result)
        raise SystemExit("系统回归未通过，已分别保存核对结果和未通过项。请看 incomplete.json")
    result["combined"] = combined(seal)
    result["records"] = proofs
    save(Path(os.environ["CUTRANS_PROOF_DIR"]) / "verified.json", result)
    print("构建 104 核对完成，复核", len(proofs), "份记录")


if __name__ == "__main__":
    main()
