"""Validate the sealed 0.38 app, independent artifacts and cross-host results.
Run once more from a clean customer profile before managed cache reclamation.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/"tools"))
from freeze import build, verify, require, release, files, sha, headless, app, binary

require(build == 89, "本脚本绑定构建 89 的源码和验收记录，当前构建请运行 tests/system/regression.py")
sys.path.insert(0,str(release/"SDK"))
from client import Client,install_services


def read(file):
    return json.loads(file.read_bytes())


def command(*args):
    subprocess.run([sys.executable, "-B", *args],check=True,cwd=ROOT)


def release_probes(records,seal):
    """Reject measurements from the first freeze or a development binary."""
    def evidence(name):
        return read(records/name)
    def actual_host(data):
        return data["host"]==seal["headless"] and data["desktop"]==seal["binary"]
    rebuilt=evidence("rebuild89/proof/standalone32.json")
    require(all(rebuilt[k]==seal[k] for k in ("inputs","app","runtime","sdk","archive")),
            "独立目录重建结果和正式发行物不同")
    joint=evidence("regress89/proof/joint-check.json")
    accepted=evidence("regress89/proof/executables32.json")
    require(actual_host(accepted) and joint["headless"]==seal["headless"] and
            joint["desktop"]==seal["binary"] and joint["sdk"]==seal["archive"] and
            len(joint["suites"])==36 and joint["suites"]==accepted["suites"] and
            len(accepted["unit"]["packages"])==87,"联合回归未覆盖当前完整交付")
    matrix=evidence("factory89/proof/factory-matrix.json")
    counts=matrix["summary"]
    require(actual_host(matrix["binaries"]) and matrix["sdk"]==seal["archive"]
            and counts["desktopMatchesMCP"] and counts["noWrite"] and counts["compositions"]==61
            and counts["editors"]==31 and counts["packages"]==87,"出厂接回范围或程序不正确")
    catalog=evidence("factory89repo/proof/repository.json")
    require(catalog["installed"]==88 and catalog["verifiedAllReceipts"],"缺少安装回执")
    work=evidence("factory89/proof/sample-comparison.json")
    require(actual_host(work) and work["archive"]==seal["archive"] and work["checked"]==108
            and not work["different"] and work["originalUnchanged"] and work["importByteIdentical"],
            "作品原件、导入或采样与参考记录不一致")
    decoded=evidence("decode89/proof/decode38.json")["builds"]["current"]
    require(decoded["package"]==sha(release/"Plugins/ct.decode.cti") and decoded["header"]==sha(release/"SDK/api/Cutrans.h"),
            "解码实测没有使用同一份包和公开头文件")
    clock=evidence("movie89/proof/timing89.json")
    require(clock["host"]==seal["headless"] and clock["mcp"]==clock["reference"]["mcp"] and
            len(clock["trials"])>=18 and all(len(t["rows"])==120 for t in clock["trials"]), "固定时钟或 4K 像素样本不符")
    for name in ("ct.media","ct.decode","ct.decode.video"):
        require(clock["fixture"][name]==sha(release/"Plugins"/(name+".cti")), "4K 试验插件不符 "+name)
    for item in ("default89","monitor89","reference88/default88"):
        playback=evidence("movie89/proof/"+item+".json")
        require(playback["movie"]==clock["movie"] and len(playback["trials"])==3 and
                (item.startswith("reference") or playback["desktop"]==seal["binary"]) and
                all((row["presentation"]["width"],row["presentation"]["height"])==(3840,2160) and
                    row["stats"]["live_presented"]>0 for row in playback["trials"]),"播放窗口画幅或输入素材不符 "+item)
    # Do not mix a 4K source in a native window with a verified full-size surface.
    native=[]
    for item in ("reference88/native-default88","native-default89","native-monitor89"):
        window=evidence("movie89/proof/"+item+".json")
        trial,=window["trials"]
        require(window["native"] and trial["active_at_midpoint"] and window["movie"]==clock["movie"]
                and (item.startswith("reference") or window["desktop"]==seal["binary"])
                and trial["stats"]["live_presented"]>0 and len(trial["rgba"])==64, "原生播放未验证 "+item)
        native.append((trial["presentation"]["width"],trial["presentation"]["height"]))
    require(native[0]==native[1], "原配前台两组实际画幅不一致")
    playback=evidence("work89/proof/summary.json")
    require(playback["sourceUnchanged"] and playback["pausedPixelsMatched"]==len(playback["runs"])==12
            and playback["devices"]["88"]["pcmSHA256"]==playback["devices"]["89"]["pcmSHA256"],
            "原作副本和暂停后复验不符")
    timed=evidence("work89/proof/input-89.json")
    require(actual_host(timed) and timed["sdk"]==seal["archive"],"作品播放版本不符")
    delivered=evidence("core89/proof/input-89.json")
    final_environment=release.parent/"急性恋愛中毒 · 构建 89/作品环境"
    require(delivered["source"]==files(final_environment) and
            all(timed[k]==v for k,v in delivered.items() if k!="source"),
            "最终作品的文件或签名版重开音画摘要不符")
    original=timed["source"]
    metadata="Environments/急性恋愛中毒/environment.json"
    require(original.keys()==delivered["source"].keys() and
            all(k==metadata or v==original[k] for k,v in delivered["source"].items()) and
            delivered["source"][metadata]==work["environment"],
            "预演和最终交付之间作品内容发生变化")
    for name in playback["runs"]:
        trial=evidence("work89/proof/"+name)
        frames=trial["audio"]
        require(trial["activeAtMidpoint"] and trial["exitCode"]==0 and frames["callbacks"]>0 and
                frames["missing_frames"]==frames["underruns"]==0, "作品播放回调异常 "+name)
    layout=evidence("core89/proof/layout-cost.json")
    require(len(layout["0"]["events"])>0 and len(layout["6"]["events"])>len(layout["0"]["events"]),
            "缺少属性表切换测量")
    stall=evidence("regress89/proof/stall-all.json")
    slot=next(x for x in stall["gui"]["stalls"] if x["requested_ms"]==5000)
    stage=stall["gui"]["stage"]
    require(actual_host(stall) and stall["gui"]["live_edits_confirmed"] and
            slot["start_ns"]<=slot["sent_ns"]<slot["received_ns"]<slot["start_ns"]+slot["elapsed_ns"]
            and slot["elapsed_ns"]>=5_000_000_000 and len(slot["streams"])==2 and
            all(s["frames"]>0 and s["callbacks"]>0 and s["missing_frames"]==0
                for s in slot["streams"].values()) and stage["t"]>=40 and
            stage["missingFrames"]==stage["maxGapFrames"]==stage["underruns"]==0,
            "GUI 停顿期间的 MCP 或音频连续性验证失败")
    examples=evidence("contracts89/proof/abi38.json")
    require(examples["host"]==seal["headless"] and examples["archive"]==seal["archive"]
            and examples["examples"]==83 and examples["manifestChecks"]==84 and
            examples["reopened"]==86,"示例清单、打包与重开记录不完整")


def independent_probes(records,seal):
    def evidence(task, filename):
        return read(records/task/"proof"/filename)
    raw=evidence("cross89","runtime37.json")
    require(raw["executable"]==seal["headless"] and len(raw["windows"])==2
            and raw["without_clients"]["connections"]==0 and raw["owner_stops_idle_peer"],
            "独立运行时断开、重连及收尾证据不齐")
    controls=evidence("cross89","mcp37.json")
    require(controls["host"]==seal["headless"] and controls["desktop"]==seal["binary"]
            and controls["same_connection_switch"] and controls["uninstalled"],"协议入口复验不符")
    desk=evidence("cross89","desk37/views.json")
    require(desk["attached"]["selection"]==["second"] and desk["local"]["selection"]==["first"]
            and desk["confirmedAfterDisconnect"]==.75,"视图交接错误")
    service=evidence("cross89","services38.json")
    require(service["sha256"]==seal["headless"] and service["running_provider_survived_removal"]
            and service["invalid_preferences"],"服务卸载时在途实例失效")
    install=evidence("factory89repo","install38.json")
    require(install["reopened"]["canvas"]==install["mcp"]["canvas"]=="author.left"
            and "ct.ui.canvas" not in install["desktop"] and "ct.ui.canvas" in install["repair"],
            "已替换实现仍绑定原画布或不能补齐缺项")
    scenarios=set()
    independent=set()
    authors={"single89":[1],"atelier89":[1],"map89":[2],"pair89":[3,6],"panel89":[4],
             "exchange89":[4],"canvas89":[5],"carry89":[7],"pass89":[7]}
    for task,expected in authors.items():
        base=records/task/"proof"
        proof=read(base/"report.json")
        require(proof["desktop"]==seal["binary"] and proof["host"]==seal["headless"] and
                proof["sdk"]==seal["archive"] and proof["ok"] is True, "独立作者使用的版本或结果错误 "+task)
        folder=ROOT/"examples/workspaces"/task.removesuffix("89")
        require(any(folder.rglob("plugin.json")) and any(base.rglob("*.png")) and
                (folder/"README.md").is_file() and proof["scenarios"]==expected,
                "缺少独立作者的源包、说明、场景或截图 "+task)
        scenarios.update(proof["scenarios"])
        if task not in {"atelier89","exchange89","carry89"}:
            independent.update(proof["scenarios"])
    require(scenarios==independent==set(range(1,8)), "独立作者未覆盖所有指定场景")
    print("九位作者全部通过，单独核对未收到其他任务摘要的六人仍覆盖七个场景")
    prism=evidence("contracts89","frozen/prism/prism.json")
    require(len(prism)==4 and all(row["gui"]==row["expected"]==row["mcp"]==row["reopened"] and
            all(row[k]["pixels"]>0 and row[k]["guiRGB"]==row[k]["mcpRGB"] for k in ("beforeRGB","afterRGB"))
            for row in prism), "实际取景、像素覆盖或点击位置不一致")
    route=evidence("audit89","routes38/routes38.json")
    require(route["afterConflict"]==[.25,.875] and route["reopened"]==[.25,.625] and route["activeAfterDelete"]==2,
            "并发编辑命令错误")
    pair=evidence("core89","surfaces38/report.json")
    require(pair["left"]["desktop"] and pair["left"]["encoding"]=="none" and pair["saved"]==[.62,.375] and pair["committed"]==2,"独立视图未复用原图")


def main():
    # The release review fixture must also stay inside this managed task.
    os.environ["TMPDIR"]=os.environ["CUTRANS_SCRATCH_DIR"]
    command("tests/tooling/dev_releases.py")
    seal=verify()
    records=ROOT/".local/task-records"
    core=records/"core89/proof"
    sdk=release/"SDK"
    exe=release/app/headless
    plugins=release/"Plugins"
    env=release/"独立作者的编辑台"
    require(len(read(plugins/"index.json"))==87,"出厂包数有变")
    command("tools/plugins/factory.py","--check","--sdk",sdk,"--out",plugins)
    command("tools/plugins/repository_cli.py","check",release/"插件仓库")
    command("tools/plugins/profile_root.py","check",release.parent/"急性恋愛中毒 · 构建 89/作品环境")
    command("tools/plugins/profile_root.py","check",env)
    release_probes(records,seal)
    independent_probes(records,seal)
    image=read(core/"image.json")
    require(image["digest"]==sha(release.parent/image["name"]) and image["mounted"]
            and image["packages"]==0 and image["app"]==seal["binary"],"镜像摘要或内容不一致")
    offline=read(core/"offline32.json")
    require(offline["binary"]==seal["binary"] and offline["archive"]==seal["archive"],"离线版本不一致")
    require({name:sha(plugins/(name+".cti")) for name in offline["services"]}==offline["serviceHashes"],
            "外置服务与离线重编试验所用包不同")
    for name in ("first","resize"):
        point=read(core/name/"frontends.json")
        require(point["gui_block_s"]>=4.99 and point["including_disable_ms"]<5000 and
                point["final"]==point["initial"]+1 and point["fallback"],"界面阻塞影响编辑 "+name)
        require(point["build"]==release.name and "InvalidCanvasHeight" in point["formIssue"] and
                "root.children[1]" in point["treeIssue"],"组件树诊断丢失")
    command("tests/system/performance/compare_desktops.py","verify","--verify-dir",records/"perf89/proof")
    handoff=read(core/"handoff38.json")
    for i, digest in enumerate(handoff["screenshots"].values(),1):
        require(sha(core/f"bench-{i}.png")==digest,"样例窗口图片已变化")
    require(handoff["files"]==files(env) and handoff["desktop"]==seal["binary"] and
            handoff["sdk"]==seal["archive"],"接手环境不是最终验收版")
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as scratch:
        work=Path(scratch)
        home=work/"profile"
        proc=dict(os.environ,HOME=str(work),TMPDIR=str(work)+"/",CFFIXED_USER_HOME=str(work),CUTRANS_HOME=str(home))
        install_services(exe,home,plugins,env=proc)
        client=Client(exe,home=home,mode="isolated")
        client.env.update(proc)
        with client as c:
            require(len(c.tools())==78,"命令注册不完整")
            c.call("env.import",environment="交付检查",path=str(env))
            space=c.call("open",environment="交付检查")["space"]
            meta=c.call("read",space=space,id=1,metadataOnly=True)
            require(meta["plugin"]=="tidal.seascape" and "value" not in meta,"局部读取不正确")
            target=dict(space=space,observer="author",viewId="first")
            c.call("view.create",**target,id=1,position={"t":2})
            require(c.call("view.attach",**target)["position"]["t"]==2,"没有恢复视图")
            changed=c.call("patch",space=space,id=1,revision=meta["revision"],
                           patches=[{"op":"replace","path":"/sun","value":64}])
            require(c.call("read",space=space,id=1,path="/sun")["value"]==64,"提交没有更新值")
            c.call("undo",space=space)
            rev=c.call("env.flush",space=space)["savedRevision"]
            require(rev==changed["revision"]+1,"撤销未保存")
        snapshot=work/"last.png"
        raw=subprocess.check_output([release/app/binary,"--studio","--silent","--environment","交付检查",
            "--id","1","--nanoui-script=live:0.35","--nanoui-snapshot="+str(snapshot)],cwd=work,env=proc,timeout=45)
        status=json.loads(raw)
        require(status["id"]==1 and status["revision"]==rev and not status["message"] and
                snapshot.stat().st_size>5000 and status["route"]=="stage" and not status["layoutIssue"] and status["services"]["gui"]["calls"],"最后一次真正打开失败")
        print("新用户安装、MCP 读写、视图、撤销、存盘和正式窗口重开通过",rev)
    print("独立交付核对完毕",seal["version"])


if __name__=="__main__":
    main()
