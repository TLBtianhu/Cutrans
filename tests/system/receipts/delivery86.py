"""Reopen a delivered environment from an empty profile using the actual signed programs."""
import argparse
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import only_services, prepare_services
import disk

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))
from freeze import app, binary, build, digest, headless, release, require, save, sha, verify
from delivery.signal_av import pcm


def read(path):
    return json.loads(path.read_bytes())


def check_evidence(rec, packages, folder):
    """Cross-check the bytes tested, rather than trusting a successful process exit."""
    records = ROOT / ".local/task-records"
    # Each report is checked against the final signed binaries below.
    def evidence(task):
        routes = {
            "factory": ("screen", "banks", "singing"),
            "suites": ("tests", "check", "cross", "embed", "iris", "orbit", "reed", "tide"),
            "obs": ("extra", "scope", "choices"),
            "memory": ("trace", "gui"),
            "stream": ("sample", "forecast", "bench"),
            "model": ("multi", "live", "views", "cache", "theme"),
            "wire": ("perf", "png"),
            "flight": ("async", "worker"),
            "ink": ("charts",),
        }
        owner = next((name for name, checks in routes.items() if task in checks), task)
        if task in {"kiln","moss","blend","vistas","react"}:
            return records / "regress86" / "proof" / task
        if task in {"prism","course","relay"}:
            return records / "speed86" / "proof" / task
        if task == "wave":
            return records / "model86" / "proof" / task
        return records / f"{owner}86" / "proof"

    def report(task, name):
        # Reports are addressed by the task that ran the check on THIS build.
        return read(evidence(task) / (name + ".json"))

    hashes = dict(host=rec["headless"], desktop=rec["binary"], runtime=rec["compiler"])
    reb = report("main", "standalone32")
    for key in ("binary", "compiler", "headless", "archive", "inputs"):
        require(rec[key] == reb[key], "重建未匹配 " + key)
    require(report("main", "offline32")["binary"] == rec["binary"], "离线探针版本不同")
    av = report("tests", "signal-av")
    require(av["host"] == hashes["host"] and av["h264Cuts"] == 47 and av["variableRate"]["checks"] == 21,
            "切点或变速检查未完成")
    matrix = report("screen", "factory-matrix")
    require(matrix["binaries"] == hashes, "矩阵测试并非本次发行程序")
    # The matrix records the manifest+bitcode hash. The integration suite
    # separately checks each complete archive, including its JSON encoding.
    payloads = {k: read(release / "Plugins" / (k + ".cti"))["sha256"] for k in packages}
    require({k: v["digest"] for k, v in matrix["packages"].items()} == payloads, "验收的插件发生变化")
    stats = matrix["summary"]
    entries = list(read(release / "Plugins/index.json").values())
    count = sum(bool(item.get("projection")) for item in entries)
    editors = sum(len(item.get("editors", {})) for item in entries)
    require(len(entries) == stats["packages"] and editors > 0 and count > 0, "出厂索引不完整")
    require(stats["desktopMatchesMCP"] and stats["noWrite"] and stats["compositions"] == stats["layouts"] == count,
            "出厂合成验证不完整")
    require(stats["editors"] == editors and len(matrix["editsOnCopy"]) >= 12, "专业编辑器或动作缺失")
    for theme in ("light", "dark"):
        shots = evidence("screen") / "factory" / theme
        require(len(list(shots.glob("*.png"))) == count + editors, "缺少窗口图片 " + theme)
    core = report("check", "executables32")
    require(all(core[k] == v for k, v in hashes.items()), "集成测试程序已变化")
    require(core["unit"]["packages"] == packages, "集成包不一致")
    require(set(core["suites"]) >= {"candidates", "asset32", "graph", "attach", "local_gui", "validator", "planning", "locate",
                                    "availability", "navigation", "clip_location", "tracks_location", "rig_demand"},
            "基础套件不全")
    require(report("tests", "identity/identity")["desktop"] == hashes["desktop"], "定位测试版本不符")
    desk = report("tests", "studio/studio")
    require(desk["binary"] == hashes["desktop"] and len(desk["steps"]) >= 12, "桌面场景不全")
    assets = report("check", "asset32")
    require(assets["host"] == hashes["host"] and assets["file_unchanged"] and assets["retry"]
            and assets["id_before_kill"] < assets["id_after_restart"], "持久化检查不完整")
    audio = report("live", "audio34")
    require(audio["frozen"] and audio["checked_device_streams"] == 6
            and audio["simultaneous_streams_during_stalls"] >= 4, "音频测试未覆盖完整条件")
    for field, key in (("desktop", "binary"), ("headless", "headless"), ("runtime", "compiler"), ("sdk", "archive")):
        require(audio[field] == rec[key], "音频测试版本不同 " + key)
    data = report("live", "stall-all")
    require(all(data[k] == v for k, v in hashes.items()), "主线程休眠测试版本不同")
    gui = data["gui"]
    pauses = gui["stalls"]
    require([p["requested_ms"] for p in pauses] == [500, 2000, 5000], "未按要求阻塞")
    for p in pauses:
        require(p["elapsed_ns"] >= p["requested_ms"] * 1_000_000, "阻塞时间不足")
        require(p["start_ns"] < p["sent_ns"] < p["received_ns"] < p["start_ns"] + p["elapsed_ns"],
                "没有在停顿期间完成跨连接修改和复核")
        require(len(p["streams"]) >= 2 and all(v["callbacks"] > 0 and v["frames"] > 0 and not v["missing_frames"]
                for v in p["streams"].values()), "设备未持续取样")
    for route in ("stage", "attached"):
        s = gui[route]
        require(s["checksum"] == s["reference_checksum"] and not s["underruns"] and not s["missingFrames"],
                "交付样本不符 " + route)
    # A sleeping UI thread never proves that real callbacks release the shared session.
    parallel = report("multi", "parallel-all")
    require(all(parallel[k] == v for k, v in hashes.items()), "插件并发测试程序不符")
    events = {e["case"]: e for e in parallel["records"]}
    require(set(events) == {"gui", "gui-action", "render", "validate", "action", "conflict",
                            "pointer", "locate", "stale", "close"} and parallel["connections"] >= 4
            and parallel["reopened"] and parallel["disk_revision"] == parallel["window"]["revision"],
            "并发场景或重开验证不全")
    for name, event in events.items():
        start, end = event["start_ns"], event["end_ns"]
        require(not event["on_main_thread"] and end - start >= 5_000_000_000
                and start <= event["sent_ns"] <= event["received_ns"] <= event["edit_ns"]
                < event["first_new_sample_ns"] < end and event["callbacks"] > 0
                and not event["missing_frames"] and not event["underruns"], "并发编辑或供声失败 " + name)
        require((event["outcome"] == "completed") == (name not in {"conflict", "stale", "close"}),
                "过期提交处理不符 " + name)
    for case, stamp in (("gui", "gui_edit_read_ns"), ("gui-action", "gui_second_window_ns")):
        event = events[case]
        require(event["start_ns"] < event[stamp] < event["end_ns"], "桌面操作未在插件返回前完成 " + case)
    render = events["render"]
    peer = render["overlap"]
    require(peer["thread"] != render["thread"] and peer["overlap_ns"] >= 4_000_000_000
            and peer["start_ns"] < render["sent_ns"] < render["first_new_sample_ns"] < peer["end_ns"],
            "求值、定位、编辑和供声没有同时进行")
    independent = report("cross", "together")
    require(independent["archive"] == rec["archive"] and independent["host"] == hashes["host"]
            and independent["desktop"] == hashes["desktop"] and len(set(independent["pids"])) == 5
            and len(independent["packages"]) == 4 and len(independent["reopened"]) == 4
            and independent["image"] == "StaleInput" and independent["nav"]["position"]["t"] == 4
            and independent["gui"]["value"]["heated"] and independent["threadNs"] > 0
            and independent["initial"] + 5 == independent["revision"] == independent["window"]["revision"],
            "独立插件在同一个编辑空间的验证不完整")
    for field in ("loomTiming", "imageTiming", "locateTiming"):
        timer = independent[field]
        clock = ("realtime", "monotonic").index(timer["clock"])
        require(timer["end"] - timer["start"] >= 5_000_000_000 and len(independent["checked"]) == 5 and
                all(timer["start"] < point[clock] < timer["end"] for point in independent["checked"]),
                "三位独立作者的插件没有同时运行 " + field)
    kiln = report("kiln", "timeline")
    reopened = [row["data"] for row in kiln if row["event"] == "reopened"]
    rejected = {row["data"]["err"] for row in kiln if row["event"].startswith("finish ") and "err" in row["data"]}
    require(kiln[-1]["event"] == "passed" and len(reopened) == 3
            and all(item["value"]["peak"] <= item["value"]["limit"] for item in reopened)
            and rejected == {"Conflict", "PluginValidationFailed"}, "慢校验的合并、冲突或重开未通过")
    moss = report("moss", "moss")
    first, second, recomputed = moss["runs"]
    require(first["begin"] < first["verified"] < first["gui_verified"] < first["end"]
            and second["begin"] < second["verified"] < second["end"]
            and second["error"]["err"] == "StaleInput"
            and all(point["computed"] == point["stitches"] for point in (first, recomputed))
            and moss["saved"]["revision"] == moss["saved"]["savedRevision"], "长计算中未正确复核输入")
    cut = report("extra", "cut-slow")
    require(cut["binary"] == rec["binary"] and cut["host"] == rec["headless"] and not cut["on_main_thread"]
            and cut["start_ns"] < cut["sent_ns"] < cut["received_ns"] < cut["gui_read_ns"] < cut["end_ns"]
            and cut["elapsed_ns"] >= 5_000_000_000, "CUT 校验影响其他操作者")
    env_test = report("scope", "environment-stall")
    require(env_test["binaries"]["cutrans"] == rec["binary"] and env_test["duplicateOpenShared"]
            and env_test["importHiddenUntilPublish"] and env_test["concurrentDestinationPreserved"]
            and len(env_test["checks"]) == 6, "环境发布冲突或打开状态验证不完整")
    chooser = report("scope", "organize-slow")
    require(chooser["sha256"]["cutrans"] == rec["binary"] and chooser["sha256"]["cutrans-headless"] == rec["headless"]
            and chooser["checks"]["inspectNoValidation"] and chooser["checks"]["sourceRetained"]
            and chooser["checks"]["guiDuringValidation"] and chooser["checks"]["mcpDuringValidation"]
            and all(chooser["checks"].values()), "整理页选择来源、复制或并行打开不完整")
    job = report("scope", "job-detach")
    require(job["host"] == rec["headless"] and job["duplicateAdoption"]["entered"] == 2
            and job["duplicateAdoption"]["accepted"] == 1, "后台任务重复提交")
    nav = report("tests", "navigation-matrix/matrix")
    require(nav["headless"] == rec["headless"] and nav["desktop"] == rec["binary"]
            and nav["runtime"] == rec["compiler"], "多层往返测试程序不匹配")
    require(all(packages.get(k) == v for k, v in nav["packages"].items()), "导航插件已变化")
    for target in ("space", "puppet", "audio"):
        walks = nav["mcp"][target]["walks"]
        require({w["sync"] for w in walks} == {True, False}, "缺少返回路径 " + target)
        for walk in walks:
            back = nav["gui"][target + ("-sync" if walk["sync"] else "-return")]
            last = walk["back"][-1]
            require(back["depth"] == 0 and back["id"] == last["id"] and back["time"] == last["t"]
                    and len(walk["steps"]) == len(walk["back"]) >= 2, "桌面和 MCP 位置不符 " + target)
    focus = nav["gui"]["audio-focus"]
    require(focus["selectionPath"] == "/tracks" and focus["selection"] == ["solo"], "成员焦点丢失")
    picker = report("scope", "download/results")
    online = report("scope", "download")
    require(picker["desktop"] == rec["binary"] and {"disabled", "enabled", "partial", "factory",
            "cancelled", "catalog"} <= set(picker["steps"]), "插件管理场景不全")
    require(online["http"]["catalog"] == online["local_batch"]["packages"] == len(packages) + 1
            and online["killed_worker_recovered"] and online["restored_environment"], "仓库验收不完整")
    image = report("main", "image")
    require(image["mounted"] and image["app"] == rec["binary"]
            and sha(release.parent / image["name"]) == image["digest"], "镜像不匹配")
    artwork = report("factory", "sample-comparison")
    table, = (folder / "Environments").glob("*/environment.json")
    require(artwork["environment"] == sha(table) and not artwork["different"]
            and set(artwork["samples"]) == set(read(table)["compositions"])
            and all(len(group) >= 12 for group in artwork["samples"].values()), "旧作抽样检查未通过")
    require(report("tests", "blind/results")["gui"] == rec["binary"], "三种界面与宿主不匹配")
    cross = report("tests", "mixed-time")
    installed = {p.stem: sha(p) for p in (release / "时间映射/Packages").glob("*/*/*.cti")}
    require(cross["packages"] == installed and cross["archive"] == rec["archive"]
            and cross["leaf"]["time"] == cross["times"][-1] and cross["leaf"]["depth"] == 3
            and cross["return"]["depth"] == 0 and cross["return"]["time"] == 0
            and cross["leaf"]["revision"] == cross["return"]["revision"] == cross["revision"]
            and cross["pixels"] >= 273, "跨作者组合与交付内容不符")
    iris = report("iris", "iris")
    orbit = report("orbit", "orbit")
    reed = report("reed", "slitscan")
    tide = report("tide", "results")
    require(sum(v["pixelMatches"] for v in iris["frames"]) >= 194 and iris["gui"]["leaf"]["depth"] == 2,
            "时序摄影缺少双层实测")
    require(orbit["sampling"]["pixelComparisons"] >= 59049 and orbit["sampling"]["memoHits"] > 0,
            "星盘像素或缓存验证不足")
    require(sum(v["pixels"] for v in reed["samples"]) >= 1494
            and reed["submillisecond"]["positions"][4]["position"]["t"] == .0004, "终点线验证不足")
    require(len(tide["samples"]) >= 8 and all(s["roundTrip"] for s in tide["samples"])
            and tide["purgeError"] == "NoLocation" and tide["movedBack"] == [8.5,5,7],
            "非视觉映射未验全")
    reads = report("check", "auto-reads")
    require(reads["host"] == rec["headless"] and reads["enabled"]["callbacks"] < reads["disabled"]["callbacks"]
            and reads["cases"] >= 26, "跨请求复用缺少独立计数")
    banks = report("banks", "banks33")
    require(banks["host"] == rec["headless"] and banks["gui"] == rec["binary"]
            and len(set(item["pcm"] for item in banks["voices"].values())) == 2, "双库发声或验收版本不匹配")
    require(set(banks["voices"]) == {"local.adachi-rei", "local.kasane-teto"} and
            all({row["rate"]: row["windows"] for row in v["windows"]} == {44100: 5, 48000: 5, 96000: 5}
                for v in banks["voices"].values()), "双库多采样率检查缺失")
    require(report("factory", "default")["pcm"] == {k:v["pcm"] for k,v in banks["voices"].items()},
            "日常启动配置的歌手与独立环境不一致")
    voice = report("singing", "voice-resources")
    take = report("singing", "voice-gui")
    require(voice["executable"] == rec["headless"] and voice["desktop"] == take["desktop"] == rec["binary"]
            and len({t["pcm"] for t in voice["takes"]}) == 3 and all(t["preview"] == t["pcm"] for t in voice["takes"])
            and voice["reopenedAfterUninstall"] == voice["takes"][-1]["pcm"] and len(voice["rejected"]) == 3
            and take["pcm"] == voice["takes"][0]["pcm"] and take["before"] + 1 == take["after"]
            and take["afterDiscard"] == take["before"] and take["afterRemoval"] == take["after"],
            "配音预览、采纳或卸载后复核不符")
    bulk = report("choices", "resource-bulk")
    require(bulk["host"] == rec["headless"] and bulk["desktop"] == rec["binary"]
            and bulk["addedPackages"] >= 100 and set(bulk["unchanged"]) >= {"projection", "pins", "disk", "revision"},
            "资源候选影响作品或没有验完")
    require(report("choices", "resource-busy")["released"], "只读任务结束后仍占用包")
    controls = report("embed", "embedded/report")
    require(len(controls["providers"]) == 14 and controls["twoTargets"] == {"3": 9, "4": -9}
            and sum(bool(v.get("surfaces")) for k,v in controls.items() if k.startswith("ct.fx.")) == 14,
            "嵌入效果器的可定位目标不完整")
    real = report("sample", "long/playback")
    require(real["host"] == rec["binary"] and {r["flag"] for r in real["totals"]} == {0, 1}
            and all(r["callbacks"] > 0 and not r["missing_frames"] and not r["underruns"] for r in real["totals"]),
            "实际作品的预取对照或设备供声异常")
    for flag in (0, 1):
        window = report("sample", f"foreground/play-{flag}")
        require(window["activeAtMidpoint"] and window["closedNormally"] and window["sourceUntouched"]
                and window["desktop"] == rec["binary"] and window["host"] == rec["headless"],
                "前台播放核对不完整")
    work = report("scope", "scheduling")
    require(work["mcp_host"] == rec["headless"] and work["jobs"]["same_target_serial"]
            and work["cold"]["corrupt_rejected"] and work["observations"]["four_overlap_ms"] >= 4000
            and report("scope", "asset-concurrent")["closed_while_saving"], "并发或冷载测试不完整")
    new_data = report("blend", "blend82")
    require(len(new_data["frames"]) == 4 and new_data["restored"] == new_data["received"]
            and len(new_data["packages"]) == 3, "独立作者的可选资源验证失败")
    panels = report("vistas", "report")
    require(panels["plugin.set"] == panels["uninstall"] == "InvalidObservation"
            and len(panels["byteIdenticalAfterRemoval"]) == 4 and len(panels["packages"]) == 2,
            "独立嵌入编辑器影响作品或旧观察仍有效")
    stock = report("react", "report")
    races = stock["races"]
    require(sorted(e["result"] for e in races) == sorted(["ok"]*2 + ["StaleInput"]*5 + ["Conflict"])
            and all(e["enteredNs"] < e["readBackNs"] < e["leavingNs"]
                    for e in [*races, stock["guiAction"], stock["cutDuringAction"]]),
            "独立作者的 GUI、MCP 与 CUT 修改没有在慢操作期间完成")
    for width in (1280, 3840):
        bench = report("bench", f"prerender33-{width}")
        require(all(bench[k] == v for k, v in hashes.items()) and bench["width"] == width
                and len(bench["trials"]) >= 9 and len(bench["gui"]) == 3 and bench["mcp_pictures"] >= 70
                and bench["mcp_live_pictures"] > 0 and bench["rgba_checks_per_trial"] >= 90,
                f"预取、签名桌面和独立 MCP 对照不完整 {width}")
    split = report("trace", "prerender33-3840-split")
    require(split["sequence_sha256"] == bench["sequence_sha256"] and split["host"] == rec["headless"]
            and all(sum(t["mode"] == mode for t in split["trials"]) == 3 for mode in ("local", "cache", "demand"))
            and all(not t["process"]["projection_cache"] for t in split["trials"] if t["mode"] == "local"),
            "独立缓存实验的输入、输出或配置不符")
    deferred = report("async", "pending34")
    graphics = report("metal", "metal34")
    views = report("views", "views34")
    admission = report("cache", "admission34")
    active = report("forecast", "stream")
    for proof in (deferred, graphics, views):
        require(proof["host"] == rec["headless"] and proof.get("desktop", proof.get("app")) == rec["binary"],
                "异步、GPU 或引用测试没有使用本次签名程序")
    a = deferred["gui"]
    require(a["shared_pending"]["worker_calls"] == a["shared_pending"]["released"] == 1
            and a["peer_png"] == a["slow_png"] and a["edit_read_ms"] < a["slow_ms"]
            and all(case["workers"] == case["released"] == 2 for case in a["parallel_controls"].values())
            and deferred["mcp"]["cancel"]["events"][-4:] == ["cancel","exit","join","release"]
            and deferred["mcp"]["fresh_commit"] and deferred["mcp"]["stale"].startswith("StaleInput"),
            "异步任务的交付、取消、复核或订阅失效")
    trace = graphics["mcpTrace"]
    require([line for line in trace if line.startswith("cpu ")] == ["cpu 4 shared"]
            and len([line for line in trace if line.startswith("drop ")]) == 4
            and graphics["native"]["wrongFormatRejected"] and graphics["gui"]["edit"] == [10,90],
            "纹理传递、终端同步或编辑回读不符合约定")
    require(views["race"]["error"] == "StaleRevision" and views["windows"]["conflict"]["localEdits"]["conflicts"] == 1,
            "并发改指或冲突草稿的显示不一致")
    require(admission["host"] == rec["headless"] and
            all(0 < row["peak_bytes"] <= 96*1024**2 and row["borrowed_bytes"] > 0 and row["skipped"] > 0
                for row in admission["on"]["stats"]) and len(admission["on"]["stats"]) > 0, "共享缓存未受控")
    require(active["runtime"] == rec["compiler"] and active["uncacheable"]["hits"] == 0
            and active["cancellations"].count("join") == active["cancellations"].count("release") == 2,
            "时间流错误复用或取消后未回收")
    fixed = report("trace", "memory/edits")
    caches = [row for t in fixed["trials"] for row in t["process"]["projection_cache"]]
    require(fixed["host"] == rec["headless"] and fixed["mcp_checked"] >= 6
            and fixed["hot"]["local"]["n"] == fixed["hot"]["shared"]["n"] == 80
            and len(caches) == 4 and all(c["hits"] == 20 and 0 < c["peak_bytes"] <= 96*1024**2 for c in caches),
            "反复调节下游参数的 4K 对照不完整")

    from authors.independent import authors
    trial = report("main", "independent34")
    root = release / "独立软件联调"
    require(trial["authors"] == authors() and trial["host"] == rec["headless"]
            and trial["desktop"] == rec["binary"] and trial["sdk"] == rec["archive"]
            and trial["isolated"] == {"image":[1,2,3,7], "audio":[5,6,7]}
            and sha(evidence("main") / "三位作者联调.png") == trial["gui"], "独立基线或联调签名不符")
    delivered = {p.stem:sha(p) for p in root.glob("Packages/*/*/*.cti")}
    require(delivered == trial["packages"] and len(delivered) == 9 and set(delivered) == set(disk.packages(root))
            and all(delivered[k] == v for k,v in packages.items() if k in delivered)
            and all(sha(root/name) == v for name,v in trial["files"].items()), "联调环境缺件或内容变化")
    wire, png = report("perf","wire35"), report("png","png35")
    first = png["rows"][0]
    latest, previous = wire["builds"][str(build)], wire["builds"]["83"]
    require(latest["host"] == rec["headless"] and latest["desktop"] == rec["binary"]
            and latest["sdk"] == rec["archive"] and latest["client"] == sha(release/"SDK/client.py")
            and latest["png_sha256"] == first["new"]["png_sha256"]
            and previous["png_sha256"] == first["old"]["png_sha256"]
            and wire["source"] == sha(ROOT/"tests/system/delivery/wire.py")
            and report("perf","replay83-current")["release"]["host"] == previous["host"],
            "4K 对照的原程序、旧流重放或逐字节 PNG 不匹配")
    require(wire["images"]["png"] == first["rgba_sha256"] and wire["runs"] >= 9
            and wire["delivery"]["bypass_verified"] == 6*(wire["runs"]+1)
            and wire["delivery"]["point_checks"] == 2*(wire["runs"]+1),
            "裁剪、文件、原图复核或反查缺项")
    theme = report("theme", "appearance35")
    exchange = report("gui", f"gui-frames-{build}/exchange")
    desktop_cost = report("gui", f"gui-frames-{build}/playback-4k")
    require(desktop_cost["desktop"] == rec["binary"] and desktop_cost["headless"] == rec["headless"]
            and [trial["watch"] for trial in desktop_cost["runs"]] == [False, True, True, False]
            and all(trial["stats"]["live_presented"] > 0 for trial in desktop_cost["runs"]),
            "订阅开关未覆盖同一桌面版本的完整测试")
    charts = report("charts", "charts35")
    names = report("suites", "asset-names35")
    require(names["headless"] == rec["headless"] and names["removedWithUndoRedo"]
            and names["reopened"] and names["steps"], "素材后缀和大编号清理未覆盖")
    require(theme["binary"] == exchange["desktop"] == charts["desktop"] == rec["binary"]
            and exchange["headless"] == rec["headless"] and theme["cutUnchanged"]
            and len(charts["gestures"]) >= 8 and len(charts["gui"]) >= 6 and len(charts["mcp"]) >= 6,
            "主题、画布交互或交换测试不完整")
    for mode in ("light", "dark"):
        require(all(exchange[mode][key] for key in ("still", "editor", "playback", "paused"))
                and all(mode+"-"+bg in theme["samples"] for bg in ("gray", "checks", "black", "white", "narrow")),
                "缺少窗口衬底或播放测试 "+mode)
    queue = report("worker","yield35")
    require(queue["desktop_sha256"] == rec["binary"] and queue["headless_sha256"] == rec["headless"]
            and queue["sdk_sha256"] == rec["sdk"]["api/Cutrans.h"] and len(queue["trials"]) >= 3
            and all(r["parked"] > r["workers"] and not r["missing_frames"] and r["callbacks"]
                    for r in queue["trials"])
            and queue["gui_mcp"]["completed_while_waiting"] and not queue["gui_mcp"]["missing_frames"]
            and queue["gui_mcp"]["silent_frames"] > 0, "等待、恢复和供声验收不全")
    model = report("model","checkpoints35")
    seek, wave = report("wave", "seek"), report("wave","integration")
    require(model["frozen"] and model["host"] == rec["headless"] and len(model["on"]["cases"]) >= 80
            and any(r.get("restored") for r in model["on"]["cases"])
            and all(r["host"] == rec["headless"] and r["desktop"] == rec["binary"] for r in (wave, seek))
            and seek["script_sha256"] == sha(ROOT / "examples/native_adapters/wave/seek.py")
            and seek["packages"]["expand"] == delivered["quietspan.expand"] and seek["checked_windows"] >= 192
            and not seek["different_frames"] and seek["validation"]["repeated_jump"]["replay_frames"] == 0
            and seek["validation"]["history_changed"]["restored_or_start"] == 0,
            "状态恢复、实际插件、历史失效或样本复验失败")
    blind = {}
    for name in ("prism", "course", "relay"):
        actual = report(name,"integration")
        require(actual["host"] == rec["headless"] and actual["desktop"] == rec["binary"]
                and actual["sdk"] == rec["archive"] and actual["gui"] and actual["mcp"]
                and actual["baseline"] == sha(evidence(name)/"baseline.json"), name+" 独立接入证据不全")
        blind[name] = sha(evidence(name)/"integration.json")
    handoff = report("main", "handoff35")
    from freeze import files
    require(handoff["host"] == rec["headless"] and handoff["desktop"] == rec["binary"]
            and handoff["sdk"] == rec["archive"] and handoff["mismatch"]
            and handoff["baseline"][4] == handoff["restored"] != handoff["edited"][4]
            and handoff["files"] == files(release / "三位作者的画布")
            and len(handoff["screens"]) == 3 and all(sha(evidence("main") / f"independent35-{i}.png") == value
                                                    for i,value in handoff["screens"].items()), "同一环境合并验证不完整")
    from receipts.proof36 import verify36
    return dict(current=verify36(rec), suites=core["suites"], blind=blind, standalone=trial["authors"], pending=a["shared_pending"], gpu=graphics["native"]["device"],
                performance={version: wire["profiled"][version]["filtered_sdk"]["timing"]["call_ms"]
                             for version in ("83", str(build))},
                retainedRereads=wire["delivery"]["bypass_verified"], desktopWatchAddedMs=desktop_cost["addedMsPerPresented"],
                budget=admission["on"]["stats"], factory=stats, stalls=pauses, parallel=list(events),
                actualPlayback=real["totals"], singers=list(banks["voices"]), effects=len(controls["providers"]),
                resourceCount=bulk["addedPackages"], autoReads=reads["cases"],
                samples=gui["stage"]["outputFrames"],
                recoveredAssets=assets["restored_after_delete"], pictureSamples=artwork["checked"],
                navigation=list(nav["mcp"]), digest=image["digest"], independent=cross["packages"])


def open_copy(folder, work, directory, proof):
    sys.path.insert(0, str(directory / "SDK"))
    from client import Client
    host, gui = (directory / app / name for name in (headless, binary))
    home = work / "profile"
    label = "空配置接手"
    env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work)+"/", CUTRANS_HOME=str(home))
    env.pop("CUTRANS_RUNTIME", None)
    inner, = (folder / "Environments").iterdir()
    before = disk.files(folder)
    doc = disk.read(inner)
    require(doc["comps"]["1"]["plugin"] == "ct.edit", "需要以 ct.edit 作为 1 号合成的全片环境")
    require(set(disk.packages(folder)) == set(doc["packages"]), "随附的插件和对照表不符")
    for archive in folder.glob("Packages/*/*/*.cti"):
        require(sha(archive) == sha(directory / "Plugins" / archive.name), "环境含非本次插件 " + archive.name)
    prepare_services(host, home, env=env)
    c = Client(host, home=home, mode="isolated")
    c.env = env
    with c:
        require(only_services(c), "安装配置非空")
        c.call("env.import", environment=label, path=str(folder))
        space = c.call("open", environment=label)["space"]
        state = c.call("state", space=space)
        require(state["revision"] == doc["revision"], "导入丢失修订")
        def observe(signal):
            return c.call("observe", space=space, id=1, request=dict(t=36, rate=48000, frames=4096,
                                                                           width=320, height=180, signal=signal))
        full, audio, image = (observe(s) for s in ("both", "audio", "image"))
        require("image" not in audio and "audio" not in image, "单信号仍求值了另一端")
        require(audio["audio"] == full["audio"] and any(pcm(audio)), "音频不同或全静音")
        png = base64.b64decode(image["image"], validate=True)
        require(image["image"] == full["image"] and png.startswith(b"\x89PNG"), "选择画面改变了结果")
        require(c.call("env.flush", space=space)["savedRevision"] == doc["revision"], "保存修订不一致")
    profile = home / "Environments" / label
    stamp = disk.stamp(profile)
    shot = proof / "交接桌面.png"
    run = subprocess.check_output([gui, "--silent", "--studio", "--environment", label, "--id", "1",
                                   "--nanoui-dark", f"--nanoui-snapshot={shot}"],
                                  env=env, cwd=work, timeout=80)
    view = json.loads(run)
    require(not view["message"] and view["revision"] == doc["revision"] and view["id"] == 1, "打开全片失败")
    require(stamp == disk.stamp(profile), "预览重写了环境")
    require(disk.files(folder) == before and disk.files(profile) == disk.files(inner), "导入重开改写了内容")
    return dict(environment=sha(inner / "environment.json"), revision=doc["revision"], compositions=len(doc["comps"]),
                materials=len(doc["assets"]), seconds=36, image=digest(png), audio=digest(pcm(audio)),
                screenshot=sha(shot), desktop=view)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--records", action="store_true", help="仅供原构建 86 对照其当时的签名验收记录")
    p.add_argument("--environment", type=Path, default=ROOT / f"out/works/急性恋愛中毒 · 构建 {build}/作品环境")
    args = p.parse_args()
    if args.records and build != 86:
        p.error("--records 绑定构建 86 的任务记录。复验当前交付请省略该选项。")
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    rec = verify()
    subprocess.run([sys.executable, "-B", ROOT / "tools/plugins/factory.py", "--sdk", release / "SDK",
                    "--out", release / "Plugins", "--check"], check=True)
    packages = {p.stem: sha(p) for p in (release / "Plugins").glob("*.cti")}
    summary = dict(version=rec["version"], archive=rec["archive"], packages=packages)
    if args.records:
        summary["verified"] = check_evidence(rec, packages, args.environment)
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        summary["handoff"] = open_copy(args.environment.resolve(), Path(tmp).resolve(), release, proof)
    save(proof / "delivery32.json", summary)
    print("交付复验通过", summary["version"], len(packages), "包，空配置 MCP 导入与桌面重开通过")


if __name__ == "__main__":
    main()
