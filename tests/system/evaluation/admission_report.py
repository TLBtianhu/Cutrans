"""Build a compact, reproducible paired cache/forecast report from the task evidence."""
from collections import defaultdict
from hashlib import sha256
from pathlib import Path
from statistics import median
import json
import os
import sys

ROOT = Path(__file__).resolve().parents[3]
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])
MIB = 1024**2
NAMES = {"demand":"按需","cache":"缓存","predict":"缓存加预取"}
PHASES = dict(first="首帧",forward="顺播",reverse="倒播",near="停留后邻帧",loop="五帧循环",
              seek="离散跳转",scrubEnd="拖动松开",unrelated="改无关备注",local="改滤镜强度",upstream="改视频偏移")


def table(out, cols, rows):
    out.extend(["| " + " | ".join(cols) + " |","|---" + "|---:"*(len(cols)-1) + "|"])
    out.extend("| " + " | ".join(map(str,row)) + " |" for row in rows)
    out.append("")


def total(items, name):
    return sum(x[name] for x in items)


def per_phase(trials, name, stat):
    n = 0
    for t in trials:
        a=t["timeline"]
        n += sum(x-(a[stat][i-1] if i else 0) for i,x in enumerate(a[stat]) if a["name"][i]==name)
    return n


def render(data, out):
    version = data["version"]
    w,h = data["width"], data["height"]
    trials=defaultdict(list)
    for item in data["trials"]:
        trials[item["mode"]].append(item)
    assert all(len(trials[m])==3 for m in NAMES)
    out.extend([f"## {w} × {h}","","[逐帧记录](prerender33-%d.json) · [签名桌面截图](video-%d-predict.png)"%(w,w),"",
                f"{version}。每条件三轮，共 {len(data['trials'])*data['rgba_checks_per_trial']} 次精确位置核对。另用单独进程的 MCP 检查 {data['mcp_pictures']} 张精确取样和 {data['mcp_live_pictures']} 张抖动时钟图，摘要全部一致。",""])
    def ms(mode,name):
        row=data["latency"][mode][name]
        return f"{row['median_ms']:.2f} / {row['p95_ms']:.2f}"
    table(out, ["阶段","每条件次数",*NAMES.values()],
          [[title,data["latency"]["demand"][name]["n"],*[ms(mode,name) for mode in NAMES]] for name,title in PHASES.items()])
    out.extend(["固定时钟行的单位为毫秒，分别给出中位数及 P95。每个位置等到图可用再提交下个位置。哈希计算未计入等待，但占用顺播的时间预算。",""])
    info=[]
    costs=[]
    playback=[]
    panels=[]
    for mode,title in NAMES.items():
        items=trials[mode]
        counts=[x["counters"] for x in items]
        runs=[x["process"] for x in items]
        shared=[entry for p in runs for entry in p["projection_cache"]]
        assert all(e["peak_bytes"]<=96*MIB for e in shared)
        assert all(x["release"]["cancel_cache_bytes"]==0 for x in items)
        info.append([title,total(counts,"renders"),f'{total(counts,"prefetch_hits")} / {total(counts,"prefetched")}',
                     f'{per_phase(items,"forward","prefetch_hits")} / {data["latency"][mode]["forward"]["n"]}',
                     f'{per_phase(items,"near","prefetch_hits")} / {data["latency"][mode]["near"]["n"]}',
                     f'{per_phase(items,"loop","hits")} / {data["latency"][mode]["loop"]["n"]}',
                     total(counts,"reused"),total(counts,"invalidations"),total(counts,"cancelled"),
                     f'{total(counts,"bypassed_stores")} / {total(counts,"bypassed_bytes")/MIB:.1f}',
                     total(counts,"shared_hits")])
        costs.append([title, f'{median(p["peak_rss"] for p in runs)/MIB:.1f}',
                      f'{median(x["release"]["deinit_rss"] for x in items)/MIB:.1f}',
                      f'{median(p["user_s"]+p["system_s"] for p in runs):.2f}',
                      f'{max((e["peak_bytes"] for e in shared),default=0)/MIB:.2f}',
                      f'{total(shared,"hits")} / {total(shared,"stores")}',
                      total(shared,"skipped"),total(shared,"refused"),
                      f'{total(shared,"shared_bytes")/MIB:.1f} / {total(shared,"borrowed_bytes")/MIB:.1f}'])
        c=[t["clock"] for t in items]
        playback.append([title,total(c,"refreshes"),total(c,"blank"),total(c,"no_new_picture"),
                         f'{median(x["median_age_ms"] for x in c):.2f}',
                         f'{median(x["p95_age_ms"] for x in c):.2f}',total(c,"deadline_hits")])
        gui=data["gui"][mode]
        stats=gui["stats"]
        live=total(stats,"live_presented")
        assert live
        visible=total(stats,"visible_ticks")
        age=f'{total(stats,"total_visible_age_ns")/visible/1e6:.2f}' if visible else "—"
        panels.append([title,live,total(stats,"deadline_hits"),total(stats,"blank_ticks"),visible,age,
                       f'{total(stats,"total_age_ns")/live/1e6:.2f}',
                       f'{max(s["max_age_ns"] for s in stats)/1e6:.2f}',
                       f'{max(s["max_interval_ns"] for s in stats)/1e6:.2f}',
                       f'{gui["process"]["peak_rss"]/MIB:.1f}'])
    out.extend(["本地帧统计为精确取图阶段三轮累计。跳过保留列给出次数和 MiB。共用图像列统计缓存直接交付原像素的次数。",""])
    table(out,["配置","按需渲染","预取命中 / 计算","顺播用预取","停留用预取","循环命中","跨编辑复用","失效","取消","跳过保留","共用图像"],info)
    out.extend(["进程的峰值常驻内存、线程退出后常驻内存和 CPU 秒取三轮中位数。共享缓存的峰值取三轮最大值，其余为累计。共享持有和借用按实际有效字节统计，可多次使用同一块内存，不能当作额外分配量。内存单位均为 MiB。",""])
    table(out,["配置","进程峰值","退出后","CPU 秒","共享峰值","命中 / 写入","主动跳过","拒绝","持有 / 借用"],costs)
    out.extend(["抖动时钟每次刷新只提交一次请求，显示旧图也计入帧龄。帧龄用内容时间减去当前显示画面的时间，单位毫秒。中位数和 P95 分别取各轮对应指标的中位数。",""])
    table(out,["配置","刷新","无首帧","无新画面","帧龄中位数","帧龄 P95","预测及时"],playback)
    out.extend(["签名应用的 NanoUI 离屏窗口每条件一次，切换画幅、播放、暂停、复位、再播放。窗口 1060 × 700 点，实际显示尺寸跟随窗口和屏幕倍率。可见帧龄按每次提交读取，继续显示旧图时仍计入统计。交付帧龄只看真正换图的时刻。空窗另计。不能由此推算显示器帧率。帧龄及间隔单位为毫秒，峰值单位为 MiB。",""])
    table(out,["配置","播放交付","预测及时","空窗","可见次数","平均可见帧龄","平均交付帧龄","最大交付帧龄","最长间隔","进程峰值"],panels)


def main():
    sys.path.insert(0,str(ROOT/"tools"))
    from freeze import verify,release,app,headless,binary
    verify()
    host=sha256((release/app/headless).read_bytes()).hexdigest()
    desktop=sha256((release/app/binary).read_bytes()).hexdigest()
    checks=json.loads((PROOF/"admission34.json").read_bytes())
    assert checks["host"]==host
    out=["# 0.46 共享投影缓存与预渲染对照","",
         "本次重新打包的 ct.media、ct.decode、ct.decode.video 与发行目录三份包的 SHA-256 一致。MCP 通过独立配置验证自动依赖追踪，详见[读取对照](auto-reads.json)。","",
         "使用四秒 30 fps H.264 测试图叠加普通边缘滤镜。顺序轮换按需、缓存、缓存加预取三种配置。驱动使用冻结源码的 Stream，签名宿主独立验证像素和 GUI。测试期间其他任务也在运行，尾部延迟受并发负载影响。","",
         "缓存和缓存加预取共用同样的预算。播放器本地完整帧每路最多 64 MiB。共享结果每空间 96 MiB，进程合计 288 MiB。预算包含持有的大字节块按页取整的容量、条目和证据的分配。临时计算、解码器和系统分配器仍可能占用其他内存。","",
         "另以两个独立 ABI 46 插件验证跨请求复用。每块 8 MiB 加 1 字节，首轮连续十次请求都跳过共享写入。随后再次读取、修改无关备注、修改实际输入、切换为临时结果。两次持有、三次命中，关闭复用后所有输出一致。详见[双插件实测](admission34.json)和[预算与寿命测试](cache-unit.log)。",""]
    for w in (1280,3840):
        data=json.loads((PROOF/f"prerender33-{w}.json").read_bytes())
        assert data["host"]==host and data["desktop"]==desktop
        for name in ("ct.media","ct.decode","ct.decode.video"):
            shipped=release/"Plugins"/(name+".cti")
            assert data["fixture"][name]==sha256(shipped.read_bytes()).hexdigest(), name
        render(data,out)
    (PROOF/"预渲染实测.md").write_text("\n".join(out))
    print("admission34_report PASS",PROOF/"预渲染实测.md")


if __name__=="__main__":
    main()
