"""Read back build 99, the local work copy and the signed acceptance evidence.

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
    require(build == 99, "此证据集只对应构建 99")
    seal = verify()
    head, desk, kit = [seal[k] for k in ("headless", "binary", "archive")]
    subprocess.run([sys.executable, "-B", ROOT / "tests/release_layout.py", "--compare-sources"], check=True)
    hashes = {}

    def read(task, name):
        path = RECORDS / task / "proof" / (name + ".json")
        hashes[path.relative_to(RECORDS).as_posix()] = sha(path)
        return json.loads(path.read_bytes())

    image = read("main99", "image")
    require(image["mounted"] and image["app"] == desk and
            image["digest"] == sha(release.parent / image["name"]), "镜像与桌面摘要不一致")
    offline = read("main99", "offline")
    require(offline["binary"] == desk and offline["appOnly"] and not offline["explicitRuntime"], "空机检查")
    joint = read("joint99", "joint-check")
    require((joint["headless"], joint["desktop"], joint["sdk"]) == (head, desk, kit), "回归程序与冻结记录不同")
    for name, digest in joint["reports"].items():
        require(sha(RECORDS / "joint99/proof" / (name + ".json")) == digest, "报告已变化 " + name)
    stall = joint["timing"]["fiveSeconds"]
    require(joint["timing"]["underruns"] == 0 and stall["elapsed_ns"] >= 5_000_000_000 and
            stall["start_ns"] <= stall["sent_ns"] < stall["received_ns"] < stall["start_ns"] + stall["elapsed_ns"]
            and len(stall["streams"]) == 2 and all(
                s["frames"] >= 240000 and s["missing_frames"] == 0 and s["edit_to_callback_ns"] > 0
                for s in stall["streams"].values()), "桌面阻塞期间编辑与声音的连续性")
    matrix = read("matrix99", "factory-matrix")
    require((matrix["binaries"]["host"], matrix["binaries"]["desktop"], matrix["sdk"]) ==
            (head, desk, kit), "矩阵程序与冻结记录不同")
    summary = matrix["summary"]
    require(summary["desktopMatchesMCP"] and summary["noWrite"] and
            summary["packages"] == joint["packages"] == 88 and summary["compositions"] == 61
            and summary["players"] == 7 and summary["editors"] == 31, "出厂矩阵不完整")
    fixed = read("val99", "values")
    require(fixed["hosts"][-1] == head and all(not fixed[k]["pinnedDifferences"] for k in
            ("ct.score.sheet", "ct.puppet", "ct.score.tracks")), "固定行键后仍有差异")
    states = read("main99", "states40")
    require(states["host"] == head and states["returnedLevels"] == list(range(15, 0, -1)), "逐级恢复不完整")
    require(read("blind99", "bindings")["twoClients"]["invalid"] == "AboveMaximum", "共享状态越界未拒绝")
    page = read("tv99", "page/results")
    require(page["gui"] == desk and len(page["trials"]) == 6 and all(
        v["position"]["t"] == v["picked"] and abs(v["picked"] - (v["first"] + 10 * v["fraction"])) < 1e-9
        and v["timeline"]["span"] == 10 and v["timeline"]["first"] == v["after"] ==
        (10 if v["fraction"] == 1 else v["first"]) for v in page["trials"].values()), "两端拾取结果不同")
    for task, name in (("tv99", "focus92/focus"), ("tl99", "navigation-matrix/matrix")):
        record = read(task, name)
        require((record["headless"], record["desktop"]) == (head, desk), name)
        if task == "tv99":
            change = record["window"]["changed"]
            require(change["selection"] == [change["track"]] == ["a"], "轨道和选择不同步")
        else:
            nav = record["gui"]
            require(nav["space-return"]["time"] == 12.25 and nav["space-sync"]["time"] == 12.75
                    and nav["peer"]["position"]["t"] == 2.75 and all(
                        (nav[k]["time"], nav[k]["rulerFirst"], nav[k]["rulerSpan"]) == (12.375, 11.125, 5)
                        for k in ("puppet-sync", "audio-sync")), "四种合成的定位或取景不一致")
    views = read("timeline99", "timeline40")
    timeline = views["gui"]
    ranges = timeline["ct.edit/main"]["displayed"]
    require(len(views["mcp"]) == 7 and set(timeline) == set(views["mcp"]) | {"ct.canvas"}
            and timeline["ct.canvas"]["transport"] is False
            and all((timeline[k]["first"], timeline[k]["span"], timeline[k]["time"]) ==
                    (1.125, 5, 2.25) for k in views["mcp"]) and len(ranges) == 2 and all(
        abs(x["first"] - 1.125) < 1e-8 and abs(x["span"] - 5) < 1e-8 for x in ranges.values()), "画布取景")
    peers = read("tl99", "navigation-concurrency")
    concurrent = [r for r in peers.values() if isinstance(r, dict) and "editReadMs" in r]
    require(len(concurrent) >= 17 and all(r["editReadMs"] < r["slowMs"] for r in concurrent), "慢定位阻塞其他连接")
    palette = read("blind99", "map")
    require(palette["release"] == release.name and palette["mcpArc"]["span"] == 90 and
            palette["otherObserverArc"]["span"] == palette["independentArc"]["span"] == 360, "取景隔离")
    scope = read("blind99", "scope")
    require(scope["release"] == release.name and scope["saved"]["revision"] == 1, "校准信号")
    survey = read("blind99", "survey")
    require(survey["release"] == release.name and survey["reopened"] == 3 and survey["noLocation"] == "NoLocation", "回声测绘")
    dense = read("blind99", "dense")
    require(dense["pages"]["entries"] == 1344 and dense["foreignPress"]["error"] == "InvalidObservation", "跨连接点选")
    pair = read("pair99", "pair")
    require(pair["release"] == release.name and pair["selectionRevision"] == 1 and pair["reopenedRevision"] == 4, "双状态")
    route = read("route99", "route")
    require(route["mcp"]["value"] == route["reopened"]["value"] and route["reopened"]["revision"] == 3, "展馆定位")
    times = read("perf99", "comparison")
    require(times["after"] == seal["version"] and times["directory"]["after"]["host"] == head
            and times["before"] == "Cutrans 0.39.0 (97)" and times["pairs"] == 3
            and times["trials"] == 200 and times["warmup"] == 20, "计量程序或采样次数不一致")
    for surface in ("desktop", "mcp"):
        before, after = (times["directory"][k][surface] for k in ("before", "after"))
        require(before["sha256"] == after["sha256"] and before["targets"] == after["targets"] ==
                after["selected"]["rows"] == 12288, "对象目录不一致 " + surface)
    for name in ("view90", "sheets", "mcp37"):
        report = read("extra99", name)
        require((report["host"], report["desktop"]) == (head, desk), "入口程序不同 " + name)
        if name == "sheets":
            require(report["conflict"]["gui_message"] and report["closed"]["zone"] == "home",
                    "编辑期间未处理冲突或关闭")
        if name == "mcp37":
            require(report["same_connection_switch"] and report["uninstalled"], "MCP 切换或卸载")
    for phase in ("first", "resize"):
        gui = read("extra99", phase + "/frontends")
        require(gui["build"] == release.name and gui["first"] == (phase == "first")
                and gui["fallback"] and gui["invalid_rejected"] and gui["gui_block_s"] >= 5
                and gui["connected_wrote_and_read_ms"] < 5000, "入口替换 " + phase)
    routes = read("extra99", "routes38/routes38")
    services = read("extra99", "services38")
    install = read("extra99", "install38")
    require(routes["desktop_sha256"] == desk and routes["reopened"] == [.25, .625]
            and services["sha256"] == head and services["running_provider_survived_removal"]
            and install["reopened"]["canvas"] == "author.left", "工作区或服务重开")
    eq = read("extra99", "eq-flow")
    client = read("extra99", "gui-install/results")
    window = client["windows"]["reopen"]
    require((eq["binary"], eq["headless"], eq["archive"]) == (desk, head, kit)
            and eq["offline"]["serverStopped"] and not eq["offline"]["afterRemoval"]
            and eq["offline"]["regenerated"] and eq["comparison"]["dryIdentical"]
            and eq["comparison"]["sampleCount"] == 48000 and eq["comparison"]["expectedHalf"] ==
            eq["audio"]["newOffline"]["wet"] == eq["audio"]["newAfterUpdate"]["wet"]
            and eq["audio"]["first"]["wet"] == eq["audio"]["oldOffline"]["wet"], "均衡器离线复验")
    require(client["binary"] == desk and client["windows"]["empty"]["packages"] == 0
            and len(client["receipts"]) == window["packages"] == 7 and window["offline"]
            and window["editor"] == "ct.fx.equalizer/main", "桌面下载安装与重开")
    reference = read("work97", "pinned-work")
    work = read("work99", "pinned-work")
    grid = read("work99", "work-grid")
    files = read("work99", "current-work")
    root = ROOT / "out/急性恋愛中毒 · 构建 99/作品环境"
    require((work["binary"], work["headless"], work["sdk"]) == (desk, head, kit)
            and len(work["frames"]) == 40 and len(work["reverseCuts"]) == 20, "作品采样不完整")
    require({p.relative_to(root).as_posix(): sha(p) for p in root.rglob("*") if p.is_file()} == files["all"],
            "交付环境与验收副本不一致")
    require(reference["version"] == times["before"] and work["reference"] ==
            hashes["work97/proof/pinned-work.json"] and set(reference["pins"]) | {"ct.timeline"} ==
            set(work["pins"]) and len(work["pins"]) == 17, "对照版本或作品依赖不符")
    require(reference["frames"] == work["frames"] == grid["frames"] and files["revision"] == grid["revision"] == 18
            and files["pins"] == work["pins"] and files["hashes"] == work["hashes"]
            and len(files["all"]) == work["originalFilesUnchanged"] == grid["originalFilesUnchanged"] == 49
            and all(files["all"]["Environments/急性恋愛中毒/" + name] == digest
                    for name, digest in work["hashes"].items()), "作品或音画采样与留档不一致")
    parent = grid["offset"]["parent"]
    require(parent["delay"] == .016 and parent["source"] == 1 and parent["navigation"] ==
            {k: [36.016, 36, 36, 36.5, 36.516] for k in ("6", "8")}, "外层引用的音画位置不一致")
    review = read("audit99", "review")
    require(review["current"] == release.relative_to(ROOT).as_posix() and not review["candidates"]
            and all(review["pinned"][review["current"] + "/" + key] == count
                    for key, count in (("Plugins", 88), ("Packages", 89), ("插件仓库", 89))), "当前发行核对")
    proof = dict(version=seal["version"], reports=hashes, factory=summary, workFiles=len(files["all"]),
                 historyReviewErrors=review["errors"], timing=joint["timing"])
    save(Path(os.environ["CUTRANS_PROOF_DIR"]) / "acceptance.json", proof)
    print("已核对", seal["version"], len(hashes), "份报告。旧存储单列保留", list(review["errors"]))


if __name__ == "__main__":
    main()
