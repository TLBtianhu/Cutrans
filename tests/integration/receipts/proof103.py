"""Read back build 103 and its acceptance records under dev_task.py finish.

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
    path = RECORDS / (task + "43") / "proof" / (name + ".json")
    proofs[str(path.relative_to(RECORDS))] = sha(path)
    return json.loads(path.read_bytes())


def runtime(seal):
    rebuilt = read("build", "standalone")
    for key in ("inputs", "source_tree", "app", "runtime", "sdk", "archive"):
        require(rebuilt[key] == seal[key], "独立重建不一致 " + key)
    require(not any(p.startswith(("plugins/", "sdk/", "examples/", "out/", "dev/"))
                    for p in seal["source_tree"]), "宿主输入含有外部开发目录")
    image = read("build", "image")
    require(image["mounted"] and image["app"] == seal["binary"] and image["packages"] == 0 and
            image["digest"] == sha(release.parent / image["name"]), "镜像与应用不同")
    standalone = read("sdk", "independent")
    require(standalone["kitUnchanged"] and standalone["files"] == len(seal["sdk"]), "作者 SDK 有变动")
    for name in ("base", "build"):
        cold = read(name, "offline")
        require(cold["binary"] == seal["binary"] and cold["compiler"] == seal["compiler"] and
                cold["appOnly"] and not cold["explicitRuntime"] and cold["missingEmbeddedRejected"]
                and cold["cold"] and cold["rebuilt"], "空机或断网复验不全")
    first = read("published", "release-plugins")
    require(first["sdk"] == seal["archive"] and first["keptDist"] and
            first["repository"] == sha(release / "插件仓库/index.json") and
            first["factory"] == sha(release / "Plugins/index.json") and
            first["sources"] == sha(release / "Plugins/sources.json"), "发行源变动")
    archive = read("plugins", "factory")
    require(archive["cti"] == first["packages"] == 115 and archive["schemas"] == 74 and
            archive["releaseArchiveFilesMatched"] == len(files(release / "Plugins")) and
            archive["indexSHA256"] == first["factory"], "独立重编归档差异")
    authors = read("authors", "verification")
    require(authors["archive"] == seal["archive"] and authors["desktop"] == seal["binary"]
            and authors["headless"] == seal["headless"] and authors["checkedManifests"] == 165
            and authors["reopenedExamples"] == 164 and authors["manifestOnly"] == "test.pitch32"
            and authors["allRepeatedHashesEqual"], "独立示例核验不符")
    return dict(dmg=image["digest"], sdkFiles=standalone["files"], hostInputs=len(seal["source_tree"]),
                manifests=authors["checkedManifests"], reopened=authors["reopenedExamples"])


def distribution(seal):
    eq = read("proof", "eq-flow")
    comp, audio, cache = eq["comparison"], eq["audio"], eq["offline"]
    require(eq["binary"] == seal["binary"] and eq["headless"] == seal["headless"] and
            eq["archive"] == seal["archive"] and sum(p["installed"] for p in eq["installs"]) == 20 and
            eq["update"]["plugin"] == "ct.fx.equalizer" and eq["update"]["installed"] == 1, "EQ 样本或更新不符")
    require(comp["sampleCount"] == 48000 and comp["dryIdentical"] and
            comp["expectedHalf"] == audio["newOffline"]["wet"] == audio["newAfterUpdate"]["wet"] and
            audio["oldOffline"]["wet"] == audio["first"]["wet"] and cache["serverStopped"] and
            not cache["afterRemoval"] and len(cache["regenerated"]) == cache["cacheEntriesBefore"] == 10,
            "离线重建或干湿声检查不符")
    gui = read("proof", "gui-install/results")
    update = read("proof", "plugin-update/results")
    require(gui["catalogueSize"] == 116 and len(gui["receipts"]) == 8 and
            gui["binary"] == update["binary"] == seal["binary"] and len(update["identicalCUT"]) == 3 and
            update["offline"]["serverStopped"], "桌面安装与重新打开")
    return dict(packages=gui["catalogueSize"], eqSamples=comp["sampleCount"], regenerated=len(cache["regenerated"]))


def editing(seal):
    head, desk, kit = (seal[k] for k in ("headless", "binary", "archive"))
    report = read("matrix", "factory-matrix")
    stats = report["summary"]
    require((report["binaries"]["host"], report["binaries"]["desktop"], report["sdk"]) == (head, desk, kit)
            and stats["desktopMatchesMCP"] and stats["noWrite"] and stats["packages"] == 115 and
            stats["compositions"] == 61 and stats["players"] == 7 and stats["editors"] == 31,
            "出厂包、入口核对或只读验证不完整")
    observation = read("cases", "observations")
    require(observation["host"] == head and observation["desktop"] == desk and
            observation["commits"] == dict(before=.25, gui=.75, mcp=.5, undo=.75, revision=5), "同一观察现场")
    require(len(read("ui", "ui43")["sameScreenshotSha256"]) == 7, "控件拆分前后截图不齐")
    home = read("desk", "home41/home41")
    entries = read("desk", "home42/home42")
    require(home["gui"] == entries["gui"] == desk and home["host"] == entries["host"] == head and
            home["conflict"] == {"remote": {"t": 7.875}, "retainedDraft": {"t": 8.5}} and
            entries["text"]["parked"] == 7.875 and entries["text"]["current"] == 3.5, "现场恢复和文本冲突")
    trail = read("desk", "trail41")
    states = read("views", "states40")
    require(states["host"] == trail["host"] == head and states["returnedLevels"] == list(range(15, 0, -1))
            and trail["stoppedAtDepth"] == 7 and trail["reordered"] and trail["originalFilesIntact"]
            and all(len(v) == 15 for v in trail["returned"].values()), "多层恢复与返回")
    nav = read("matrix", "navigation-matrix/matrix")["gui"]
    require(nav["space-return"]["time"] == 12.25 and nav["space-sync"]["time"] == 12.75 and
            all((nav[k]["time"], nav[k]["rulerFirst"], nav[k]["rulerSpan"]) == (12.375, 11.125, 5)
                for k in ("puppet-sync", "audio-sync")), "多层定位")
    require(len(read("matrix", "page/results")["trials"]) == 6 and
            not read("matrix", "timeline40")["gui"]["ct.canvas"]["transport"], "取景与点击")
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
    require(read("flow", "delivery")["handoff"]["revision"] == 18, "独立重开验收")
    return dict(path=record["environment"], cuts=record["cuts"], samples=probes["totalCalls"],
                checks=probes["checked"], revision=inventory["revision"])


def combined(seal):
    joint = read("joint", "joint-check")
    require((joint["headless"], joint["desktop"], joint["sdk"]) ==
            (seal["headless"], seal["binary"], seal["archive"]), "联合验收程序不符")
    for name, digest in joint["reports"].items():
        require(sha(RECORDS / "joint43/proof" / (name + ".json")) == digest, "报告已变化 " + name)
    latest = {r["case"]: r["returncode"] for r in joint["runs"]}
    require(len(latest) == 11 and not any(latest.values()) and len(joint["suites"]) == 36 and
            joint["effects"] == 33 and joint["toolCount"] == 94, "主回归未全部完成")
    pause = joint["timing"]["fiveSeconds"]
    require(joint["timing"]["underruns"] == 0 and pause["elapsed_ns"] >= 5_000_000_000 and
            pause["start_ns"] <= pause["sent_ns"] < pause["received_ns"] < pause["start_ns"] + pause["elapsed_ns"]
            and len(pause["streams"]) == 2 and all(
                s["frames"] >= 240000 and s["missing_frames"] == 0 and s["edit_to_callback_ns"] > 0
                for s in pause["streams"].values()), "桌面阻塞期间编辑或声音不连续")
    pressure = read("organize", "pressure37")["after"]
    require(pressure["ordinary_queued"] == 512 and pressure["before_first_return"] and
            pressure["superseded_before_drain"] and not pressure["refused_latest"], "前台调度")
    space = read("joint", "workspace/playback")
    require(space["liveSeconds"] == .3 and 2.05 < space["time"] < 3.5 and space["callbacks"] > 0, "播放复测不符")
    earlier = [read("onset", f"start-{n}/workspace/playback") for n in (1, 2, 3)]
    starts = read("onset", "workspace/startup")
    require(len(starts) == 8 and all(r["callbacks"] and not r["underruns"] for r in starts), "启动采样不完整")
    return dict(suites=len(joint["suites"]), cases=latest, tools=joint["toolCount"],
                failedAttempts=[r["case"] for r in joint["runs"] if r["returncode"]],
                missingFirstCallbackInThreeTrials=sum(not r["callbacks"] for r in earlier),
                startupSamplesNs=[r["audio"]["first_callback_ns"] for r in starts],
                guiStall=pause)


def layout_and_timing(seal):
    inventory = read("inventory", "inventory")
    require(inventory["current"] == release.relative_to(ROOT).as_posix() and
            inventory["releases"][inventory["current"]]["state"] == "现役", "发行入口错误")
    for folder in ("plugins/dist", "dev/sources/main", "dev/users/main"):
        require(inventory["artifacts"][folder]["pinned"] == 116, "安装或仓库不符 " + folder)
    bench = read("bench", "comparison")
    require(bench["after"] == seal["version"] and bench["pairs"] == 3 and bench["trials"] == 200,
            "交错测试的应用或输入不符")
    for i in range(bench["pairs"]):
        old, new = (read("bench", f"{which}-{i}") for which in ("before", "after"))
        require(new["host"] == seal["headless"] and all(old[k] == new[k] for k in
                ("contents", "pixels", "scope", "rounds", "warmup", "revision")), "视图计时样本不同")
        for which in ("before", "after"):
            directory = read("bench", f"directory-{which}-{i}")
            for consumer in ("mcp", "desktop"):
                require(directory[consumer]["all"]["rows"] == 12288, "图内对象总数不符")
    return dict(before=bench["before"], after=bench["after"],
                medianMs=bench["results"]["two_down_two_sync_back"]["median_ms"],
                historicalIssues=inventory["issues"])


def main():
    require(build == 103, "请使用与当前构建对应的验收资料")
    seal = verify()
    for command in (["tests/release_layout.py", "--compare-initial"],
                    ["tests/tooling/source_layout.py", "--delivery"]):
        subprocess.run([sys.executable, "-B", ROOT / command[0], *command[1:]], check=True, cwd=ROOT)
    result = dict(version=seal["version"], desktop=seal["binary"], headless=seal["headless"],
                  archive=seal["archive"], runtime=runtime(seal), packages=distribution(seal),
                  editors=editing(seal), work=work(seal), regression=combined(seal),
                  review=layout_and_timing(seal))
    for item in read("organize", "diagnostics")["files"]:
        require(sha(ROOT / item["target"]) == item["sha256"], item["source"])
    result["reports"] = proofs
    save(Path(os.environ["CUTRANS_PROOF_DIR"]) / "verified.json", result)
    print("已核对", result["version"], len(proofs), "份记录，含首次失败及复测")


if __name__ == "__main__":
    main()
