"""Validate the sealed 0.37 app, independent artifacts and cross-host results.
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

require(build == 88, "本脚本绑定构建 88 的源码和验收记录，当前构建请运行 tests/system/regression.py")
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
    rebuilt=evidence("rebuild88/proof/standalone32.json")
    require(all(rebuilt[k]==seal[k] for k in ("inputs","app","runtime","sdk","archive")),
            "独立目录重建结果和正式发行物不同")
    joint=evidence("regress88/proof/joint-check.json")
    accepted=evidence("regress88/proof/executables32.json")
    require(actual_host(accepted) and joint["headless"]==seal["headless"] and
            joint["desktop"]==seal["binary"] and joint["sdk"]==seal["archive"] and
            len(joint["suites"])==36 and joint["suites"]==accepted["suites"] and
            len(accepted["unit"]["packages"])==87,"联合回归未覆盖当前完整交付")
    matrix=evidence("factory88/proof/factory-matrix.json")
    counts=matrix["summary"]
    require(actual_host(matrix["binaries"]) and matrix["sdk"]==seal["archive"]
            and counts["desktopMatchesMCP"] and counts["noWrite"] and counts["compositions"]==61
            and counts["editors"]==31 and counts["packages"]==87,"出厂接回范围或程序不正确")
    catalog=evidence("factory88repo/proof/repository.json")
    require(catalog["installed"]==88 and catalog["verifiedAllReceipts"],"缺少安装回执")
    work=evidence("factory88/proof/sample-comparison.json")
    require(actual_host(work) and work["archive"]==seal["archive"] and work["checked"]==108
            and not work["different"] and work["originalUnchanged"] and work["importByteIdentical"],
            "作品原件、导入或采样与参考记录不一致")
    playback=evidence("sched88/proof/prerender33-3840.json")
    require(actual_host(playback) and playback["version"]==seal["version"]
            and len(playback["trials"])==9 and len(playback["gui"])==3 and playback["mcp_pictures"]>=74,
            "4K 回放基准不完整")
    timings=evidence("timing88/proof/timing88.json")
    repeat=evidence("repeat88/proof/timing88.json")
    require(timings["host"]==seal["headless"] and len(timings["trials"])==9
            and all(repeat[k]==timings[k] for k in ("host","fixture","movie","full_report","mcp"))
            and all(sum(t[step]["frames"] for t in series["totals"].values())==540
                    for series in (timings,repeat) for step in ("cold","warm")),
            "逐帧校验移出计时后的对照不完整")
    stall=evidence("regress88/proof/stall-all.json")
    slot=next(x for x in stall["gui"]["stalls"] if x["requested_ms"]==5000)
    stage=stall["gui"]["stage"]
    require(actual_host(stall) and stall["gui"]["live_edits_confirmed"] and
            slot["start_ns"]<=slot["sent_ns"]<slot["received_ns"]<slot["start_ns"]+slot["elapsed_ns"]
            and slot["elapsed_ns"]>=5_000_000_000 and len(slot["streams"])==2 and
            all(s["frames"]>0 and s["callbacks"]>0 and s["missing_frames"]==0
                for s in slot["streams"].values()) and stage["t"]>=40 and
            stage["missingFrames"]==stage["maxGapFrames"]==stage["underruns"]==0,
            "GUI 停顿期间的 MCP 或音频连续性验证失败")
    examples=evidence("samples88/proof/abi37.json")
    require(examples["host"]==seal["headless"] and examples["archive"]==seal["archive"]
            and examples["examples"]==62 and examples["manifestChecks"]==63 and
            examples["reopened"]==65,"示例清单、打包与重开记录不完整")


def independent_probes(records,seal):
    def evidence(task, filename):
        return read(records/task/"proof"/filename)
    raw=evidence("cross88","runtime37.json")
    require(raw["executable"]==seal["headless"] and len(raw["windows"])==2
            and raw["without_clients"]["connections"]==0 and raw["owner_stops_idle_peer"],
            "独立运行时断开、重连及收尾证据不齐")
    controls=evidence("cross88","mcp37.json")
    require(controls["host"]==seal["headless"] and controls["desktop"]==seal["binary"]
            and controls["same_connection_switch"] and controls["uninstalled"],"协议入口复验不符")
    desk=evidence("cross88","desk37/views.json")
    require(desk["attached"]["selection"]==["second"] and desk["local"]["selection"]==["first"]
            and desk["confirmedAfterDisconnect"]==.75,"视图交接错误")
    route=evidence("surface87",release.name+"/verify.json")
    require(route["aligned"] and list(route["packages"])==["ink.route"],"偏移画布回归失败")
    panel=evidence("schema87","88/result.json")
    require(str(panel["build"])=="88" and panel["canvasClick"]["fraction"]==.375,
            "动态高度和属性面板取景回归失败")
    require(evidence("inspect87","88/checks.json")["build"]==release.name,"校样台复验版本不一致")
    prism=evidence("prism88","prism.json")
    require(len(prism)==4 and all(case["gui"]==case["mcp"]==case["reopened"] and
            abs(case["gui"]-case["expected"])<1.e-6 for case in prism),"第三方窗口与画布编辑不一致")
    terminal=evidence("glance88","glance.json")
    require(terminal["resume"]["t"]==18 and terminal["resume"]["value"]==52 and
            len(terminal["checks"])>=33,"独立终端未通过接手验证")
    lights=evidence("return88","report.json")
    require([row["floors"] for row in lights["afterTyping"]["value"]["blocks"]]==[23,18,18]
            and list(lights["packages"])==["harbor.lights"] and lights["restoredPNG"]==lights["afterPNG"],
            "身份数组重排或移除参数板后验证失败")


def main():
    # The release review fixture must also stay inside this managed task.
    os.environ["TMPDIR"]=os.environ["CUTRANS_SCRATCH_DIR"]
    command("tests/tooling/dev_releases.py")
    seal=verify()
    records=ROOT/".local/task-records"
    core=records/"core88/proof"
    sdk=release/"SDK"
    exe=release/app/headless
    plugins=release/"Plugins"
    env=release/"独立作者的编辑台"
    require(len(read(plugins/"index.json"))==87,"出厂包数有变")
    command("tools/plugins/factory.py","--check","--sdk",sdk,"--out",plugins)
    command("tools/plugins/repository_cli.py","check",release/"插件仓库")
    command("tools/plugins/profile_root.py","check",release.parent/"急性恋愛中毒 · 构建 88/作品环境")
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
    for owner in ("adapter87","shell87","hybrid87","packets87"):
        base=records/"authors88/proof"/owner
        checks=read(base/"verified.json")
        require(checks["sdk"]==seal["archive"] and checks["binary"]==seal["binary"],"作者验收用错程序 "+owner)
        require(checks["evidence"]==sha(base/("results.json" if owner=="shell87" else "report.json")),"验收记录改变 "+owner)
        require(all(sha(ROOT/"examples/services"/owner.removesuffix("87")/r)==v for r,v in checks["files"].items()),
                "验收后作者代码已改变 "+owner)
    command("tests/system/performance/desktop_actions.py","verify","--verify-dir",records/"perf88/proof","--release",release)
    handoff=read(core/"handoff37.json")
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
                snapshot.stat().st_size>5000 and status["services"]["gui"]["calls"],"最后一次真正打开失败")
        print("新用户安装、MCP 读写、视图、撤销、存盘和正式窗口重开通过",rev)
    print("独立交付核对完毕",seal["version"])


if __name__=="__main__":
    main()
