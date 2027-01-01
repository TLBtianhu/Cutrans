"""Validate the sealed 0.39 app, independent artifacts and cross-host results.
Run once more from a clean customer profile before managed cache reclamation.
"""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/"tools"))
from freeze import build, verify, require, release, files, sha, headless, app, binary

require(build == 90, "本脚本绑定构建 90 的源码和验收记录，当前构建请运行 tests/system/regression.py")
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
    rebuilt=evidence("rebuild90/proof/standalone32.json")
    require(all(rebuilt[k]==seal[k] for k in ("inputs","app","runtime","sdk","archive")),
            "独立目录重建结果和正式发行物不同")
    joint=evidence("regress90b/proof/joint-check.json")
    accepted=evidence("regress90b/proof/executables32.json")
    require(actual_host(accepted) and joint["headless"]==seal["headless"] and
            joint["desktop"]==seal["binary"] and joint["sdk"]==seal["archive"] and
            len(joint["suites"])==36 and joint["suites"]==accepted["suites"] and
            len(accepted["unit"]["packages"])==87,"联合回归未覆盖当前完整交付")
    matrix=evidence("factory90/proof/factory-matrix.json")
    counts=matrix["summary"]
    require(actual_host(matrix["binaries"]) and matrix["sdk"]==seal["archive"]
            and counts["desktopMatchesMCP"] and counts["noWrite"] and counts["compositions"]==61
            and counts["editors"]==31 and counts["packages"]==87,"出厂接回范围或程序不正确")
    catalog=evidence("factory90repo/proof/repository.json")
    require(catalog["installed"]==88 and catalog["verifiedAllReceipts"],"缺少安装回执")
    work=evidence("factory90/proof/sample-comparison.json")
    require(actual_host(work) and work["archive"]==seal["archive"] and work["checked"]==108
            and not work["different"] and work["originalUnchanged"] and work["importByteIdentical"],
            "作品原件、导入或采样与参考记录不一致")
    stall=evidence("regress90b/proof/stall-all.json")
    slot=next(x for x in stall["gui"]["stalls"] if x["requested_ms"]==5000)
    stage=stall["gui"]["stage"]
    require(actual_host(stall) and stall["gui"]["live_edits_confirmed"] and
            slot["start_ns"]<=slot["sent_ns"]<slot["received_ns"]<slot["start_ns"]+slot["elapsed_ns"]
            and slot["elapsed_ns"]>=5_000_000_000 and len(slot["streams"])==2 and
            all(s["frames"]>0 and s["callbacks"]>0 and s["missing_frames"]==0
                for s in slot["streams"].values()) and stage["t"]>=40 and
            stage["missingFrames"]==stage["maxGapFrames"]==stage["underruns"]==0,
            "GUI 停顿期间的 MCP 或音频连续性验证失败")

    manifest=sha(release/"Plugins/index.json")
    objects=evidence("core90/proof/objects.json")
    require(objects["engine"]==seal["compiler"] and objects["index"]==manifest and
            not objects["errors"] and len(objects["loaded"])==85,"出厂位码需逐个在干净进程打开")
    tts=evidence("voice90/proof/tts-host.json")
    take=tts["new"]
    require(tts["host"]==seal["headless"] and take["sha256"]==sha(release/"Plugins/ct.tts.cti")
            and take["preview"]==take["committed"]==take["reopened"] and take["preview"]["peak"]>0,
            "系统语音核对失败")
    targets=evidence("matrix90/proof/targets.json")
    require(targets["index"]==manifest and targets["kinds"]==dict(declaration=2,native=82,portable64=3)
            and not targets["unexpected"],"平台重新打包和最终交付不同")
    command("tests/integration/targets.py","--release",release,"--check",records/"matrix90/proof/targets.json")
    command("tests/integration/cross/proof.py","--release",release,"--proof",records/"cross90/proof")
    require(evidence("core90/proof/platform.json")["nativeHints"],"访问提示缺少验收")
    require(evidence("backend90/proof/backend39.json")["compiler"]==seal["compiler"],"运行后端有变化")
    require(evidence("factory90repo/proof/install38.json")["reopened"]["canvas"]=="author.left",
            "重开后独立服务选择丢失")


def independent_probes(records,seal):
    def report(task,name="report"):
        return read(records/task/"proof"/(name+".json"))

    zig=report("core90","zig-authors")
    require(zig["files"]==files(release/"Zig 独立插件") and zig["sdk"]==seal["archive"]
            and zig["inputs"]==files(ROOT/"examples/independent39"),"新作者演示与实测输入不一致")
    mac=zig["targets"]["aarch64-macos"]
    for name in ("petal90","orbit90","ember90"):
        author=report(name)
        require(author["desktop"]==seal["binary"] and author["host"]==seal["headless"]
                and author["sdk"]==seal["archive"] and author["screenshots"],"盲测输入已改变 "+name)
    draw=report("petal90")
    require(mac["petal.nocturne.cti"]==draw["cti"] and draw["desktopReopened"]
            and draw["boundary"]["concurrentReorder"]=="merged" and len(draw["runs"])==2 and all(
            r["gui"]==r["mcp"] and r["guiRGBA"]==r["mcpPreviewRGBA"]==r["reopenedRGBA"]
            and r["guiRGBA"]!=r["initialRGBA"] for r in draw["runs"]),"双入口笔迹或复开不一致")
    orbit=report("orbit90")
    require(all(mac[key+".cti"]==orbit[key] for key in ("orbit.desk","orbit.ident")) and
            orbit["withoutDesk"]["plugins"].keys()=={"orbit.ident"} and
            orbit["guiUndo"]["revision"]==orbit["guiEdit"]["revision"]+1, "工作区解挂或撤销失败")
    ember=report("ember90")
    require(ember["oracle"]["samples"]==1215 and ember["oracle"]["maxAbsError"]<=1e-12,
            "双路时差仪参考值超出误差")
    library=ember["packages"]["ember.xcorr"]
    for target,rows in zig["targets"].items():
        require(rows["ember.xcorr.cti"]==library["cti"] and
                rows["ember.align.cti"]==ember["packages"]["ember.align"][target]["cti"],
                "引用的位码不一致 "+target)
    for case,count in (("ember",23),("dial",21)):
        record=report("guest90","linux-"+case)
        require(record["archiveSha256"]==seal["archive"] and record["rosetta"]==[False,True] and
                record["frozenSha256"]==sha(release/"frozen.json"),"Linux 验证未用冻结版")
        if case=="ember":
            require(record["cti"]==library["cti"] and record["bitcode"]==library["bitcode"]
                    and [r["lag"] for r in record["readings"]]==[2,-2,2] and max(record["curveMaxError"])<=1e-12,
                    "Linux 的原始位码或计算结果不符")
        for cpu in ("aarch64","x86_64"):
            guest=report("guest90",("ember-" if case=="ember" else "headless-")+cpu)
            require(guest["imagesRemoved"]==guest["imagesRebuilt"]>0 and guest["replies"]==count and
                    guest["interfaces"]==["lo"],"离线复验未重建 "+cpu)
    view=report("core90","view90")
    require(view["desktop"]==seal["binary"] and view["host"]==seal["headless"]
            and len({item["frame"] for item in view["sharedView"].values()})==2
            and all(view["overlap"].values()) and view["commits"]["gui"]==view["commits"]["undo"],
            "同一视图的多处画面或并发检查异常")
    route=report("core90","routes38/routes38")
    require(route["afterConflict"]==[.25,.875] and route["reopened"]==[.25,.625] and route["activeAfterDelete"]==2,
            "并发编辑命令错误")
    pair=report("core90","surfaces38/report")
    require(pair["left"]["desktop"] and pair["left"]["encoding"]=="none" and pair["saved"]==[.62,.375]
            and pair["committed"]==2,"独立视图未复用原图")


def performance(records,seal):
    from layout90 import FORM
    command("tests/integration/performance90.py","verify","--verify-dir",records/"ui90/proof")
    command("tests/integration/startup90.py","verify","--verify-dir",records/"ui90/proof")
    layout=read(records/"layout90/proof/signed/layout90.json")
    require(layout["desktop"]==seal["binary"] and len(layout["cases"])==15 and
            layout["gui"]==sha(release/"Plugins/ct.gui.cti") and
            layout["schema"]==hashlib.sha256(FORM.encode()).hexdigest(),
            "窄窗测试的桌面、GUI 服务或计数探针不一致")
    work=records/"decode90/proof/work90"
    playback=read(work/"summary.json")
    current=read(work/"input-90.json")
    require(current["host"]==seal["headless"] and current["desktop"]==seal["binary"]
            and current["sdk"]==seal["archive"] and playback["inputs"][1]==sha(work/"input-90.json"),
            "作品播放所用签名程序或输入不一致")
    # Real callbacks end at different instants. Compare equal-length sample
    # windows as well as checking each full capture against its own device.
    clip=playback["sameLengthPCM"]
    require(playback["sourceUnchanged"] and playback["pausedPixelsMatched"]==len(set(playback["runs"]))==12
            and clip["rate"]==48000 and clip["start"]==36 and clip["frames"]>2*clip["rate"]
            and clip["frames"]==min(item["offlineFrames"] for item in playback["devices"].values())
            and clip["sha256"]["89"]==clip["sha256"]["90"]
            and all(d["uniquePrefixChecks"]>0 and
                    (d["offlineFrames"]>clip["frames"] or d["pcmSHA256"]==clip["sha256"][k])
                    for k,d in playback["devices"].items()),"实际作品声画复现失败")
    runs=[]
    for name in playback["runs"]:
        row=read(work/name)
        runs.append((row["build"],row["mode"]))
        audio=row["audio"]
        require(row["activeAtMidpoint"] and row["exitCode"]==0 and audio["callbacks"]>0 and
                audio["missing_frames"]==audio["underruns"]==0,"设备播放异常 "+name)
    require(sorted(runs)==sorted([(b,m) for b in (89,90) for m in ("demand","cache","predict")]*2),
            "作品播放缺少对照场景")
    timing=read(records/"layout90/proof/timing90.json")
    for key in ("monitor","default"):
        gui=read(records/("layout90/proof/"+key+"90.json"))
        require(gui["desktop"]==seal["binary"] and not gui["native"] and gui["source"]==[3840,2160]
                and len(gui["trials"])==3 and gui["movie"]==timing["movie"] and
                all(t["presentation"]["width"]==3840 and t["presentation"]["height"]==2160
                    and t["stats"]["live_presented"]>0 for t in gui["trials"]),
                "4K 桌面样本不完整 "+key)
    require(timing["host"]==seal["headless"] and timing["mcp"]==timing["reference"]["mcp"]
            and timing["reference"]["sha256"]==sha(records/"movie89/proof/timing89.json")
            and all(len(t["rows"])==120 for t in timing["trials"]) and len(timing["trials"])==18
            and len({(t["mode"],t["round"]) for t in timing["trials"]})==18,
            "4K 像素对照或时间记录不完整")


def main():
    # The release review fixture must also stay inside this managed task.
    os.environ["TMPDIR"]=os.environ["CUTRANS_SCRATCH_DIR"]
    command("tests/dev_releases.py")
    seal=verify()
    records=ROOT/".local/task-records"
    core=records/"core90/proof"
    sdk=release/"SDK"
    exe=release/app/headless
    plugins=release/"Plugins"
    env=release/"独立作者的编辑台"
    require(len(read(plugins/"index.json"))==87,"出厂包数有变")
    command("tools/factory.py","--check","--sdk",sdk,"--out",plugins)
    command("tools/repository_cli.py","check",release/"插件仓库")
    command("tools/profile_root.py","check",release.parent/"急性恋愛中毒 · 构建 90/作品环境")
    command("tools/profile_root.py","check",env)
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
    performance(records,seal)
    desk=records/"desk90/proof"
    handoff=read(desk/"handoff38.json")
    for i, digest in enumerate(handoff["screenshots"].values(),1):
        require(sha(desk/f"bench-{i}.png")==digest,"样例窗口图片已变化")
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
