"""Read back build 102, the local work copy and the signed acceptance evidence.

Use under dev_task.py finish. This is a gate on the recorded runs for this
build, not a substitute for running regression.py against a new build.
"""
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from freeze import build, release, require, save, sha, verify

RECORDS = ROOT / ".local/task-records"


def main():
    require(build == 102, "此证据集只对应构建 102")
    seal = verify()
    head, desk, kit = [seal[k] for k in ("headless", "binary", "archive")]
    subprocess.run([sys.executable, "-B", ROOT / "tests/release_layout.py", "--compare-sources"], check=True)
    hashes = {}

    def read(task, name):
        path = RECORDS / task / "proof" / (name + ".json")
        hashes[path.relative_to(RECORDS).as_posix()] = sha(path)
        return json.loads(path.read_bytes())

    image = read("main102", "image")
    require(image["mounted"] and image["app"] == desk and
            image["digest"] == sha(release.parent / image["name"]), "镜像与桌面摘要不一致")
    offline = read("main102", "offline")
    require(offline["binary"] == desk and offline["appOnly"] and not offline["explicitRuntime"], "空机检查")
    joint = read("joint102", "joint-check")
    require((joint["headless"], joint["desktop"], joint["sdk"]) == (head, desk, kit), "回归程序与冻结记录不同")
    for name, digest in joint["reports"].items():
        require(sha(RECORDS / "joint102/proof" / (name + ".json")) == digest, "报告已变化 " + name)
    require(len(joint["suites"]) == 36 and joint["toolCount"] == 94 and joint["effects"] == 33
            and not any({r["case"]: r["returncode"] for r in joint["runs"]}.values()), "专项回归")
    for case, layout in joint["stageReflow"].items():
        require(layout["clicked"] == 7.5 and all(layout["plot"][k] == layout["monitor"][k]
                for k in ("x", "w")), "窄窗与宽窗时间尺 " + case)
    require(set(joint["stageReflow"]) == {"narrow", "wide"}, "切换窗口布局")
    stall = joint["timing"]["fiveSeconds"]
    require(joint["timing"]["underruns"] == 0 and stall["elapsed_ns"] >= 5_000_000_000 and
            stall["start_ns"] <= stall["sent_ns"] < stall["received_ns"] < stall["start_ns"] + stall["elapsed_ns"]
            and len(stall["streams"]) == 2 and all(
                s["frames"] >= 240000 and s["missing_frames"] == 0 and s["edit_to_callback_ns"] > 0
                for s in stall["streams"].values()), "桌面阻塞期间编辑与声音的连续性")
    matrix = read("matrix102", "factory-matrix")
    require((matrix["binaries"]["host"], matrix["binaries"]["desktop"], matrix["sdk"]) ==
            (head, desk, kit), "矩阵程序与冻结记录不同")
    summary = matrix["summary"]
    require(summary["desktopMatchesMCP"] and summary["noWrite"] and
            summary["packages"] == joint["packages"] == 115 and summary["compositions"] == 61
            and summary["players"] == 7 and summary["editors"] == 31, "出厂矩阵不完整")
    states = read("nav42", "states40")
    require(states["host"] == head and states["returnedLevels"] == list(range(15, 0, -1)), "逐级恢复不完整")
    require(read("nav42", "bindings")["twoClients"]["invalid"] == "AboveMaximum", "共享状态越界未拒绝")
    page = read("desk42", "page/results")
    require(page["gui"] == desk and len(page["trials"]) == 6 and all(
        v["position"]["t"] == v["picked"] and abs(v["picked"] - (v["first"] + 10 * v["fraction"])) < 1e-9
        and v["timeline"]["span"] == 10 and v["timeline"]["first"] == v["after"] ==
        (10 if v["fraction"] == 1 else v["first"]) for v in page["trials"].values()), "两端拾取结果不同")
    for task, name in (("nav42", "focus92/focus"), ("nav42", "navigation-matrix/matrix")):
        record = read(task, name)
        require((record["headless"], record["desktop"]) == (head, desk), name)
        if name.startswith("focus"):
            change = record["window"]["changed"]
            require(change["selection"] == [change["track"]] == ["a"], "轨道和选择不同步")
        else:
            nav = record["gui"]
            require(nav["space-return"]["time"] == 12.25 and nav["space-sync"]["time"] == 12.75
                    and nav["peer"]["position"]["t"] == 2.75 and all(
                        (nav[k]["time"], nav[k]["rulerFirst"], nav[k]["rulerSpan"]) == (12.375, 11.125, 5)
                        for k in ("puppet-sync", "audio-sync")), "四种合成的定位或取景不一致")
    views = read("desk42", "timeline40")
    timeline = views["gui"]
    ranges = timeline["ct.edit.editor/main"]["displayed"]
    require(len(views["mcp"]) == 7 and set(timeline) == set(views["mcp"]) | {"ct.canvas"}
            and timeline["ct.canvas"]["transport"] is False
            and all((timeline[k]["first"], timeline[k]["span"], timeline[k]["time"]) ==
                    (1.125, 5, 2.25) for k in views["mcp"]) and len(ranges) == 2 and all(
        abs(x["first"] - 1.125) < 1e-8 and abs(x["span"] - 5) < 1e-8 for x in ranges.values()), "画布取景")
    peers = read("extra102", "navigation-concurrency")
    concurrent = [r for r in peers.values() if isinstance(r, dict) and "editReadMs" in r]
    require(len(concurrent) >= 17 and all(r["editReadMs"] < r["slowMs"] for r in concurrent), "慢定位阻塞其他连接")
    eq = read("pilot102", "eq-flow")
    client = read("pilot102", "gui-install/results")
    window = client["windows"]["reopen"]
    require((eq["binary"], eq["headless"], eq["archive"]) == (desk, head, kit)
            and eq["offline"]["serverStopped"] and not eq["offline"]["afterRemoval"]
            and eq["offline"]["regenerated"] and eq["comparison"]["dryIdentical"]
            and eq["comparison"]["sampleCount"] == 48000 and eq["comparison"]["expectedHalf"] ==
            eq["audio"]["newOffline"]["wet"] == eq["audio"]["newAfterUpdate"]["wet"]
            and eq["audio"]["first"]["wet"] == eq["audio"]["oldOffline"]["wet"], "均衡器离线复验")
    require(client["binary"] == desk and client["windows"]["empty"]["packages"] == 0
            and len(client["receipts"]) == window["packages"] == 8 and window["offline"]
            and window["editor"] == "ct.fx.equalizer.editor/main", "桌面下载安装与重开")
    idx = sha(release / "Plugins/index.json")
    publication = read("publish102", "release-plugins")
    require(publication["factory"] == idx and publication["sdk"] == kit and publication["keptDist"], "作者与发布产物")
    for task, name, key, count, code in (
            ("request42", "frozen-suite", "results", 8, "returncode"),
            ("nav42", "frozen-trail", "runs", 7, "returnCode"),
            ("desk42", "desk42", "tests", 8, "code")):
        data = read(task, name)
        checks = data[key]
        require(len(checks) == count and all(c[code] == 0 for c in checks.values()), name)
        for c in checks.values():
            if task == "nav42":
                require(sha(RECORDS / task / "proof" / c["evidence"]) == c["sha256"], c["evidence"])
            if task == "desk42":
                require(sha(RECORDS / task / "proof" / c["report"]) == c["sha256"], c["report"])
            if task == "request42":
                for path, digest in c["reports"].items():
                    require(sha(RECORDS / task / "proof" / path) == digest, path)

    home = read("gui42", "home41/home41")
    require(home["gui"] == desk and home["host"] == head and len(set(home["pids"])) == 7
            and home["conflict"] == {"remote": {"t": 7.875}, "retainedDraft": {"t": 8.5}}
            and home["fromTemplate"]["target"] == 2 and not home["fromTemplate"]["position"]
            and home["revision"] == 2 and len(home["unchangedFiles"]) == 4, "GUI 重开或模板")
    for scenario, times in (("plain", [0]), ("continued", [8.5, 3.125]), ("again", [8.5, 3.125]),
                            ("partial", [3.125]), ("cleared", [0])):
        require([v["time"] for v in home["windows"][scenario]["windowViews"]] == times, scenario)
    bound = read("extra102", "viewfiles41")
    require(bound["host"] == head and len(set(bound["owners"])) == 5 and bound["killedOwner"] in bound["owners"]
            and bound["pendingStroke"]["draft"] == 59 and bound["pendingStroke"]["committed"] == bound["afterKill"]["marker"] == 0
            and bound["afterKill"]["range"]["start"] == 22 and all(bound["liveRemoval"].values())
            and bound["independentSpace"] == {"station":"independent"} and len(bound["rejected"]) >= 21,
            "中断恢复、卸载保护或并发校验")
    trail = read("nav42", "trail41")
    require(trail["host"] == head and len(set(trail["pids"])) == 3 and trail["stoppedAtDepth"] == 7
            and trail["reordered"] and trail["originalFilesIntact"] and trail["mapped"]["sync"] == 95.25
            and all(len(v) == 15 for v in trail["returned"].values())
            and [trail["returned"][k+"-sync"][-1] for k in ("left","right")] == [90.25,95.25], "深层引用")
    layout = read("desk42","presentation/presentation41")
    require(layout["gui"] == desk and layout["revision"] == 1
            and layout["custom"]["position"] == {"elapsed":6.875, "t":42.625, "station":"B3"}
            and layout["rulers"]["self"]["external"] == 0 and layout["rulers"]["external"]["external"] == 1, "控件绑定")
    req = read("request42", "request41")
    require(req["host"] == head and all(req["counters"][k] == v for k,v in req["expected"].items())
            and req["data"] != req["changed"], "求值请求或复用不符")
    compute = read("extra102","compute41")
    require(compute["binary"] == head and compute["catalogue"] == idx and compute["compositions"] == 61
            and len(compute["phases"]) == 4 and len(compute["packages"]) == 77
            and len(compute["editorPackages"]) == 30 and compute["unchangedFiles"] == 63
            and len({p["outputs"] for p in compute["phases"]}) == 1, "计算包与编辑器生命周期")
    for name in ("scope", "view90"):
        require(read("extra102", name)["host"] == head, name)

    work = read("work42","pinned-work")
    grid = read("work42","work-grid")
    reference = read("work41","pinned-work")
    bundle = read("work42","current-work")
    native = read("work42","native")
    root = ROOT / "out/急性恋愛中毒 · 构建 102/作品环境"
    require({p.relative_to(root).as_posix():sha(p) for p in root.rglob("*") if p.is_file()} == bundle["all"],
            "交付环境与验收副本不一致")
    require((work["binary"], work["headless"], work["sdk"]) == (desk, head, kit)
            and work["reference"] == hashes["work41/proof/pinned-work.json"]
            and set(work["pins"]) == set(reference["pins"]) and len(work["pins"]) == 16
            and len(work["frames"]) == 40 and len(work["reverseCuts"]) == 20
            and work["frames"] == grid["frames"] == reference["frames"] == work["beforeInstall"]["frames"]
            == work["afterRemoval"]["frames"] and bundle["revision"] == grid["revision"] == 18
            and bundle["pins"] == work["pins"] and native["host"] == head and not native["serviceCount"]
            and native["image"] == {k:v["image"] for k,v in work["frames"].items()}
            and len(bundle["all"]) == work["originalFilesUnchanged"] == grid["originalFilesUnchanged"] == 47,
            "作品依赖、音画或文件不符")
    resume = work["resume"]
    require(len(set(resume["processes"])) == 4 and resume["displayed"]["time"] == 36.625 and
            resume["overview"]["position"]["t"] == 15.625 and
            [resume[k]["position"]["t"] for k in ("manual","patched","afterSeek")] == [36.375,36.625,37.125]
            and grid["restored"]["navigation"] == grid["offset"]["parent"]["navigation"] ==
            {k:[36.016,36,36,36.5,36.516] for k in ("6","8")}, "作品恢复不符")
    scale = read("perf42","scale41")
    require(scale["depth"] == 15 and scale["host"] == head and len(scale["runs"]) == 12 and
            len({x["pid"] for x in scale["runs"]}) == 12 and scale["untouched"] == 15, "深层视图复测")
    review = read("main102", "release-review")
    require(review["current"] == release.relative_to(ROOT).as_posix() and
            all(review["artifacts"][review["current"]+"/"+key]["pinned"] == count
                for key, count in (("Plugins",115), ("Packages",116), ("插件仓库",116))), "当前发行核对")
    repro = read("test42","switch101")
    fixed = read("test42","switch_target42")
    require((fixed["desktop"],fixed["headless"],fixed["archive"]) == (desk,head,kit)
            and fixed["script"] == sha(ROOT/"tests/system/switch_target42.py"), "切换目标验收身份")
    require(set(fixed["cases"]) == {"pending-window","pending-direct","idle-window","idle-direct"}, "场景不完整")
    for case, check in fixed["cases"].items():
        pending = case.startswith("pending-")
        old = repro["cases"][case]
        require(old["cut"] == old["offset"] == ({"2":5,"3":1} if pending else {"2":1,"3":5}),
                "旧程序对照不符")
        require((check["caller"],check["target"],check["revision"]) == (2,3,4)
                and not check["message"] and check["disk"] == check["mcp"] == {"2":1,"3":5},
                "选择目标与实际写入的合成不符")
        if pending:
            elapsed = check["timingMs"]
            require(0 < elapsed["click"] <= elapsed["edit"] < elapsed["end"], "慢定位与切换未重叠")
    scenes = read("scenarios42", "entries42")
    require(scenes["host"] == head and len(set(scenes["owners"])) >= 2 and
            (scenes["entries"], scenes["targets"]) == (5, 3) and
            [scenes["parkedParent"][k]["returned"] for k in ("back","sync")] == [51, -6]
            and all(scenes["parkedParent"][k]["metres"] == 90 for k in ("back","sync"))
            and scenes["offline"]["position"]["metres"] == 23.125 and
            scenes["transferred"] == {"1":7,"2":6,"4":5}, "两个入口往返、改指或换环境")
    save_test = read("identity42","identity42")
    require(save_test["executable"] == head and len(set(save_test["owners"])) == 10 and
            all(save_test[k]["persisted"] == save_test[k]["readBeforeUnlock"] != save_test[k]["staged"]
                and save_test[k]["autosavedBeforeFinalFlush"] for k in ("view.save","view.flush")),
            "磁盘等待期间修改丢失或阻塞")
    missing = read("recover42","missing42")
    require(missing["host"] == head and missing["identicalHotCold"] and missing["redirectFileIntact"]
            and missing["parkedReadDuringStroke"] and missing["layerCount"] == 3
            and len(missing["owners"]) >= 4, "缺件时不能保留完整信息")
    multi = read("gui42","home42/home42")
    require((multi["host"],multi["gui"]) == (head,desk) and len(set(multi["pids"])) == 6
            and multi["text"] == dict(active="Front",current=3.5,edited="Side",parked=7.875)
            and len(multi["unchangedFiles"]) == 6, "窗口取景、文本或重开")
    geom = read("geometry42","geometry/geometry42")
    ticks = read("geometry42","ruler")
    clicks = [c for test in geom["desktop"] for c in test["clicks"]]
    require((geom["host"],geom["gui"]) == (head,desk) and len(clicks) == 30
            and all(abs(c["actual"]-c["expected"]) <= 1e-8 for c in clicks)
            and len(ticks["rulerClicks"]) == 7 and ticks["samples"]["time"] == 6.71875
            and all(abs(c["fullWidthTime"] - c["labelTime"]) < 1e-9 for c in ticks["rulerClicks"]),
            "实际绘图区、标尺或指针的坐标不一致")
    axes = read("present42","dynamic42/dynamic42")
    require((axes["host"],axes["desktop"]) == (head,desk)
            and axes["guiPick"][1:] == [{"object":"near"},{"object":"far"}]
            and abs(axes["guiPick"][0]["frequency"] - 400000 ** .5) < 1e-8 and axes["time"] == 6.71875,
            "遮挡或非线性映射")
    author_sdk = read("main42", "freeze")
    base = read("test42", "abi42")
    extra = read("test42", "abi42-additional")
    require(author_sdk["archive"] == kit == base["archive"] == extra["archive"]
            and base["host"] == extra["headless"] == head
            and base["manifestChecks"] == 84 and base["examples"] == 83
            and base["manifestOnly"]["name"] == "test.pitch32" and not base["manifestOnly"]["missing"]
            and sum(len(v) for v in extra["groups"].values()) == 57, "公开 SDK 与作者示例核验")
    client_sha = sha(release / "SDK/client.py")
    authors = ("river","spectrum","orbit","twin","untimed","fault")
    blind = {}
    for name in authors:
        result = read(name+"42", name)
        require((result["host"],result["desktop"],result["client"]) == (head,desk,client_sha), name)
        require(result["release"] == release.name, "独立作者产物 " + name)
        blind[name] = result
    for author, count in (("orbit", 2), ("spectrum", 2), ("river", 4), ("twin", 4), ("fault", 2)):
        require(len(blind[author]["packages"]) == count, "作者包数量 " + author)
    orbit, spectrum = blind["orbit"], blind["spectrum"]
    require(orbit["result"] == "PASS" and orbit["front"]["hit"] == "sun"
            and orbit["far"]["hit"] == "sea" and orbit["cutBefore"] == orbit["cutAfter"], "球体遮挡与还原")
    require(len(blind["river"]["unchangedCuts"]) == 3 and blind["twin"]["inactiveEntryPreserved"],
            "路径或缺件保留")
    require(len(spectrum["gui"]) == 2 and spectrum["projectionUnchangedAfterRemoval"], "频谱编辑器")
    loom = blind["untimed"]
    require(loom["live"]["cut"] == loom["offline"]["cut"] == loom["withoutEditor"]["cut"] == loom["cut"]
            and loom["lifts"] == loom["withoutEditor"]["lifts"]
            and loom["undeclared_t"] == "UnknownRequestField" and
            loom["editCopy"]["afterUndo"] == loom["editCopy"]["reopened"] == 5, "无时间请求")
    fault = blind["fault"]
    killed = fault["forcedExit"]
    require((killed["signal"], killed["committed"], killed["draft"]) == (9, 12, -12)
            and fault["concurrentCut"]["loser"] == "Conflict"
            and fault["concurrentView"]["conflict"] == "StaleView", "强退或并发修改")
    large = read("perf42","scale42")
    require(large["host"] == head and large["repeats"] == 20 and set(large["entries"]) == {"1","16","100","1000"},
            "单份文档样本不完整")
    for count, result in large["entries"].items():
        require(result["migrate"]["checked"] == int(count) and result["finalRevision"] == 623 and
                (count == "1" or result["migrate"]["rejectedIncompleteMap"])
                and result["costs"]["bound.burstUpdate"]["samples"] == 2000 and
                result["costs"]["bound.flushAfterOne"]["samples"] == 620 and
                result["costs"]["resume"]["samples"] == 20, count)
    times = read("perf42", "comparison")
    files = read("perf42", "viewfiles")
    prior_files = read("perf42","viewfiles-before")
    require(all(prior_files[k] == files[k] for k in ("initialView", "logicalView")), "视图起点或最终值不同")
    require(times["before"] == reference["version"] and times["after"] == seal["version"]
            and times["pairs"] == 3 and times["trials"] == 200 and times["warmup"] == 20
            and files["startsPerArm"] == 12 and files["pairs"] == 3, "性能对照样本")
    for pair in files["trials"]:
        require(pair["host"] == head and pair["contents"] == times["contents"] and
                len({start["pid"] for start in pair["starts"]}) == 8 and
                sum(start["resume"] for start in pair["starts"]) == 4, "进程重启计时")
    for i in range(3):
        old, new = [read("perf42", k + "-" + str(i)) for k in ("before","after")]
        require(new["host"] == head and old["host"] == reference["headless"]
                and old["pixels"] == new["pixels"] == times["pixels"]
                and old["contents"] == new["contents"] == times["contents"], "两版样本不同")
        left, right = [read("perf42", "directory-" + k + "-" + str(i)) for k in ("before","after")]
        require(right["desktopHost"] == desk and right["host"] == head and all(
            left[k][key] == right[k][key] and right[k]["targets"] == 12288
            for k in ("mcp", "desktop") for key in ("sha256", "rgbaSha256", "pixels")), "留帧查询")
    deep = read("perf42", "deep/comparison")
    require(set(deep["arms"]) == {"baseline", "leaf", "full", "leaf-pruned", "full-pruned"}
            and deep["depth"] == 15 and len(deep["order"]) == 5, "深层对照分组")
    for mode, detail in deep["arms"].items():
        expected = reference["headless"] if mode == "baseline" else head
        require(detail["host"] == expected and detail["entries"] == (16 if mode.startswith("full") else 1)
                and all(detail["summary"][n]["samples"] == 20 for n in ("1","4","16")), "深层样本 " + mode)
        for i in range(5):
            run = read("perf42", f"deep/{mode}-{i}")
            require(run["host"] == expected and run["untouched"] == 15 and run["depth"] == 15
                    and run["entriesPerView"] == detail["entries"] and run["bytesPerView"] == detail["bytes"]
                    and run["logicalView"] == deep["logicalView"] and len(run["runs"]) == 12
                    and len({r["pid"] for r in run["runs"]}) == 12, f"深层对照 {mode} {i}")
    rebuilt = read("main102","standalone")
    require(all(seal[k] == rebuilt[k] for k in ("app","sdk","runtime","archive","binary","headless")), "独立重建有差异")
    require(sha(release / "独立作者补充.md") == sha(ROOT / "docs/0.42独立作者补充.md"), "交付补充说明")
    result = dict(version=seal["version"], reports=hashes, factory=summary,
                  performance=times["results"], storage=times["viewfiles"], deep=scale["summary"],
                  deepComparison=deep["arms"], directory=times["directory"],
                  timing=joint["timing"], historyReviewIssues=review["issues"],
                  workFiles=len(bundle["all"]), authors=authors, clicks=len(clicks), entries=list(large["entries"]))
    save(Path(os.environ["CUTRANS_PROOF_DIR"]) / "acceptance.json", result)
    print("已核对",seal["version"],len(hashes),"份报告。当前交付与独立重建一致。")
    for issue in review["issues"]:
        print("保留原目录", issue)


if __name__ == "__main__":
    main()
