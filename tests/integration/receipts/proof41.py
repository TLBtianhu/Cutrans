"""Read back build 100, the local work copy and the signed acceptance evidence.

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
    require(build == 100, "此证据集只对应构建 100")
    seal = verify()
    head, desk, kit = [seal[k] for k in ("headless", "binary", "archive")]
    subprocess.run([sys.executable, "-B", ROOT / "tests/release_layout.py", "--compare-sources"], check=True)
    hashes = {}

    def read(task, name):
        path = RECORDS / task / "proof" / (name + ".json")
        hashes[path.relative_to(RECORDS).as_posix()] = sha(path)
        return json.loads(path.read_bytes())

    image = read("main41", "image")
    require(image["mounted"] and image["app"] == desk and
            image["digest"] == sha(release.parent / image["name"]), "镜像与桌面摘要不一致")
    offline = read("main41", "offline")
    require(offline["binary"] == desk and offline["appOnly"] and not offline["explicitRuntime"], "空机检查")
    joint = read("joint41", "joint-check")
    require((joint["headless"], joint["desktop"], joint["sdk"]) == (head, desk, kit), "回归程序与冻结记录不同")
    for name, digest in joint["reports"].items():
        require(sha(RECORDS / "joint41/proof" / (name + ".json")) == digest, "报告已变化 " + name)
    stall = joint["timing"]["fiveSeconds"]
    require(joint["timing"]["underruns"] == 0 and stall["elapsed_ns"] >= 5_000_000_000 and
            stall["start_ns"] <= stall["sent_ns"] < stall["received_ns"] < stall["start_ns"] + stall["elapsed_ns"]
            and len(stall["streams"]) == 2 and all(
                s["frames"] >= 240000 and s["missing_frames"] == 0 and s["edit_to_callback_ns"] > 0
                for s in stall["streams"].values()), "桌面阻塞期间编辑与声音的连续性")
    matrix = read("matrix41", "factory-matrix")
    require((matrix["binaries"]["host"], matrix["binaries"]["desktop"], matrix["sdk"]) ==
            (head, desk, kit), "矩阵程序与冻结记录不同")
    summary = matrix["summary"]
    require(summary["desktopMatchesMCP"] and summary["noWrite"] and
            summary["packages"] == joint["packages"] == 115 and summary["compositions"] == 61
            and summary["players"] == 7 and summary["editors"] == 31, "出厂矩阵不完整")
    states = read("nav41", "states40")
    require(states["host"] == head and states["returnedLevels"] == list(range(15, 0, -1)), "逐级恢复不完整")
    require(read("nav41", "bindings")["twoClients"]["invalid"] == "AboveMaximum", "共享状态越界未拒绝")
    page = read("desk41", "page/results")
    require(page["gui"] == desk and len(page["trials"]) == 6 and all(
        v["position"]["t"] == v["picked"] and abs(v["picked"] - (v["first"] + 10 * v["fraction"])) < 1e-9
        and v["timeline"]["span"] == 10 and v["timeline"]["first"] == v["after"] ==
        (10 if v["fraction"] == 1 else v["first"]) for v in page["trials"].values()), "两端拾取结果不同")
    for task, name in (("nav41", "focus92/focus"), ("nav41", "navigation-matrix/matrix")):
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
    views = read("desk41", "timeline40")
    timeline = views["gui"]
    ranges = timeline["ct.edit.editor/main"]["displayed"]
    require(len(views["mcp"]) == 7 and set(timeline) == set(views["mcp"]) | {"ct.canvas"}
            and timeline["ct.canvas"]["transport"] is False
            and all((timeline[k]["first"], timeline[k]["span"], timeline[k]["time"]) ==
                    (1.125, 5, 2.25) for k in views["mcp"]) and len(ranges) == 2 and all(
        abs(x["first"] - 1.125) < 1e-8 and abs(x["span"] - 5) < 1e-8 for x in ranges.values()), "画布取景")
    peers = read("extra41", "navigation-concurrency")
    concurrent = [r for r in peers.values() if isinstance(r, dict) and "editReadMs" in r]
    require(len(concurrent) >= 17 and all(r["editReadMs"] < r["slowMs"] for r in concurrent), "慢定位阻塞其他连接")
    eq = read("pilot41", "eq-flow")
    client = read("pilot41", "gui-install/results")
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
    publication = read("publish41", "release-plugins")
    require(publication["factory"] == idx and publication["sdk"] == kit and publication["keptDist"], "作者与发布产物")
    for task, name, key, count, code in (
            ("request41", "frozen-suite", "results", 8, "returncode"),
            ("nav41", "frozen-trail", "runs", 7, "returnCode"),
            ("desk41", "desk41", "tests", 8, "code")):
        data = read(task, name)
        checks = data[key]
        require(len(checks) == count and all(c[code] == 0 for c in checks.values()), name)
        for c in checks.values():
            if task == "desk41":
                require(sha(RECORDS / task / "proof" / c["report"]) == c["sha256"], c["report"])
            if task == "request41":
                for path, digest in c["reports"].items():
                    require(sha(RECORDS / task / "proof" / path) == digest, path)

    home = read("home41", "home41/home41")
    require(home["gui"] == desk and home["host"] == head and len(set(home["pids"])) == 7
            and home["conflict"] == {"remote": {"t": 7.875}, "retainedDraft": {"t": 8.5}}
            and home["fromTemplate"]["target"] == 2 and not home["fromTemplate"]["position"]
            and home["revision"] == 2 and len(home["unchangedFiles"]) == 4, "GUI 重开或模板")
    for scenario, times in (("plain", [0]), ("continued", [8.5, 3.125]), ("again", [8.5, 3.125]),
                            ("partial", [3.125]), ("cleared", [0])):
        require([v["time"] for v in home["windows"][scenario]["windowViews"]] == times, scenario)
    bound = read("boundaries41", "viewfiles41")
    require(bound["host"] == head and len(set(bound["owners"])) == 5 and bound["killedOwner"] in bound["owners"]
            and bound["pendingStroke"]["draft"] == 59 and bound["pendingStroke"]["committed"] == bound["afterKill"]["marker"] == 0
            and bound["afterKill"]["range"]["start"] == 22 and all(bound["liveRemoval"].values())
            and bound["independentSpace"] == {"station":"independent"} and len(bound["rejected"]) >= 21,
            "中断恢复、卸载保护或并发校验")
    trail = read("nav41", "trail41")
    require(trail["host"] == head and len(set(trail["pids"])) == 3 and trail["stoppedAtDepth"] == 7
            and trail["reordered"] and trail["originalFilesIntact"] and trail["mapped"]["sync"] == 95.25
            and all(len(v) == 15 for v in trail["returned"].values())
            and [trail["returned"][k+"-sync"][-1] for k in ("left","right")] == [90.25,95.25], "深层引用")
    layout = read("desk41","presentation/presentation41")
    require(layout["gui"] == desk and layout["revision"] == 1
            and layout["custom"]["position"] == {"elapsed":6.875, "t":42.625, "station":"B3"}
            and layout["rulers"]["self"]["external"] == 0 and layout["rulers"]["external"]["external"] == 1, "控件绑定")
    req = read("request41", "request41")
    require(req["host"] == head and all(req["counters"][k] == v for k,v in req["expected"].items())
            and req["data"] != req["changed"], "求值请求或复用不符")
    compute = read("extra41","compute41")
    require(compute["binary"] == head and compute["catalogue"] == idx and compute["compositions"] == 61
            and len(compute["phases"]) == 4 and len(compute["packages"]) == 77
            and len(compute["editorPackages"]) == 30 and compute["unchangedFiles"] == 63
            and len({p["outputs"] for p in compute["phases"]}) == 1, "计算包与编辑器生命周期")
    for name in ("scope", "view90"):
        require(read("extra41", name)["host"] == head, name)

    work = read("work41","pinned-work")
    grid = read("work41","work-grid")
    reference = read("work99","pinned-work")
    bundle = read("work41","current-work")
    native = read("work41","native")
    root = ROOT / "out/急性恋愛中毒 · 构建 100/作品环境"
    require({p.relative_to(root).as_posix():sha(p) for p in root.rglob("*") if p.is_file()} == bundle["all"],
            "交付环境与验收副本不一致")
    require((work["binary"], work["headless"], work["sdk"]) == (desk, head, kit)
            and work["reference"] == hashes["work99/proof/pinned-work.json"]
            and set(work["pins"]) | {"ct.timeline"} == set(reference["pins"]) and len(work["pins"]) == 16
            and len(work["frames"]) == 40 and len(work["reverseCuts"]) == 20
            and work["frames"] == grid["frames"] == reference["frames"] == work["beforeInstall"]["frames"]
            == work["afterRemoval"]["frames"] and bundle["revision"] == grid["revision"] == 18
            and bundle["pins"] == work["pins"] and native["host"] == head and not native["serviceCount"]
            and native["image"] == {k:v["image"] for k,v in work["frames"].items()}
            and len(bundle["all"]) == work["originalFilesUnchanged"] == grid["originalFilesUnchanged"] == 47,
            "作品依赖、音画或文件不符")
    resume = work["resume"]
    require(len(set(resume["processes"])) == 4 and resume["displayed"]["time"] == 36.625 and
            [resume[k]["position"]["t"] for k in ("manual","patched","afterSeek")] == [36.375,36.625,37.125]
            and grid["restored"]["navigation"] == grid["offset"]["parent"]["navigation"] ==
            {k:[36.016,36,36,36.5,36.516] for k in ("6","8")}, "作品恢复不符")
    scale = read("scale41","scale41")
    require(scale["depth"] == 15 and scale["host"] == head and len(scale["runs"]) == 12 and
            len({x["pid"] for x in scale["runs"]}) == 12 and scale["untouched"] == 15, "深层视图复测")
    review = read("main41", "release-review")
    require(review["current"] == release.relative_to(ROOT).as_posix() and
            all(review["artifacts"][review["current"]+"/"+key]["pinned"] == count
                for key, count in (("Plugins",115), ("Packages",116), ("插件仓库",116))), "当前发行核对")
    independent = {}
    for task, name in (("atlas41","atlas"), ("path41","path"), ("ruler41","ruler"), ("authorstudio41","studio")):
        result = independent[name] = read(task, name)
        require({head,desk,seal["sdk"]["client.py"]} <= set(result["sha256"].values()), "独立作者使用的程序或 SDK 不同 "+name)
    atlas, paper, harbor, studio = (independent[n] for n in ("atlas","path","ruler","studio"))
    require(atlas["restored_author"]["selected"] == "hub" and atlas["restored_scout"]["selected"] == "east"
            and atlas["withoutEditor"]["exported"] == ["atlas.stars"] and atlas["baseline"] == 3, "星图多观察者")
    require([r["depth"] for r in paper["desktop"]["layers"]] == [2,1,0]
            and "StaleReference" in str(paper["redirect"]["warnings"]) and "PathNotFound" in str(paper["delete"]["warnings"]), "折纸引用")
    require(harbor["export"] == dict(packages=["harbor.beacon"], views=0)
            and harbor["editedText"]["stale"] == "StaleView" and len(harbor["standalone"]) == 2
            and harbor["removal"]["viewHashUnchanged"], "雾港编辑器替换")
    require(studio["withoutMapping"] == "WrongEnvironment" and studio["mapping"] == {"1":2}
            and studio["afterClick"]["book"] == "spring" and studio["restoredImage"] == studio["editedImage"]
            and studio["clicked"]["revision"] == 2 and len(set(studio["pids"])) == 6, "分册异环境恢复")

    times = read("perf41", "comparison")
    files = read("perf41", "viewfiles")
    require(times["before"] == reference["version"] and times["after"] == seal["version"]
            and times["pairs"] == 3 and times["trials"] == 200 and times["warmup"] == 20
            and files["startsPerArm"] == 12 and files["pairs"] == 3, "性能对照样本")
    for pair in files["trials"]:
        require(pair["host"] == head and pair["contents"] == times["contents"] and
                len({start["pid"] for start in pair["starts"]}) == 8 and
                sum(start["resume"] for start in pair["starts"]) == 4, "进程重启计时")
    for i in range(3):
        old, new = [read("perf41", k + "-" + str(i)) for k in ("before","after")]
        require(new["host"] == head and old["host"] == reference["headless"]
                and old["pixels"] == new["pixels"] == times["pixels"]
                and old["contents"] == new["contents"] == times["contents"], "两版样本不同")
        left, right = [read("perf41", "directory-" + k + "-" + str(i)) for k in ("before","after")]
        require(right["desktopHost"] == desk and right["host"] == head and all(
            left[k][key] == right[k][key] and right[k]["targets"] == 12288
            for k in ("mcp", "desktop") for key in ("sha256", "rgbaSha256", "pixels")), "留帧查询")
    rebuilt = read("main41","standalone")
    require(all(seal[k] == rebuilt[k] for k in ("app","sdk","runtime","archive","binary","headless")), "独立重建有差异")
    require(sha(release / "独立作者补充.md") == sha(ROOT / "docs/0.41独立作者补充.md"), "交付补充说明")
    result = dict(version=seal["version"], reports=hashes, factory=summary,
                  performance=times["results"], storage=times["viewfiles"], deep=scale["summary"],
                  timing=joint["timing"], historyReviewIssues=review["issues"],
                  externalRulerFullWidthError=harbor["maxFullWidthError"], workFiles=len(bundle["all"]))
    save(Path(os.environ["CUTRANS_PROOF_DIR"]) / "acceptance.json", result)
    print("已核对",seal["version"],len(hashes),"份报告。当前交付与独立重建一致。")
    for issue in review["issues"]:
        print("保留原目录", issue)


if __name__ == "__main__":
    main()
