"""Measure paired frozen MCP builds and confirm that every delivery preserves its pixels."""
import argparse
import base64
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import shutil
import statistics
import struct
import subprocess
import sys
import tempfile
from time import perf_counter_ns as clock
import zlib

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/"tools"))
from freeze import build as CURRENT, banner, release as current_release

LUMA = ROOT / "examples/native_adapters/luma"
RECORDS = ROOT / ".local/task-records"
OLD = RECORDS / "luma83/proof"
PREVIOUS = 85
ABI = {83:34, PREVIOUS:35, CURRENT:46}
SIZE = dict(width=3840, height=2160)
BOX = dict(x=837, y=453, width=256, height=256)
TARGETS = dict(png={}, small=dict(maxWidth=960), crop=dict(crop=BOX),
               file=dict(encoding="file"), rgba=dict(encoding="rgba"), none=dict(encoding="none"))


def sha(data):
    return hashlib.sha256(data).hexdigest()


def read(path):
    return json.loads(path.read_bytes())


def dist(numbers):
    return dict(n=len(numbers), median_ms=round(statistics.median(numbers), 6),
                p95_ms=round(sorted(numbers)[math.ceil(.95*len(numbers))-1], 6))


def reference(tmp):
    baseline, = OLD.glob("luma-baseline-*.json")
    prev = read(OLD/"integration.json")
    files = read(baseline)["source"]["files"]
    for name in ("plugin.c","fixture/plugin.c"):
        files[name] = prev["source"][name]
    for name, entry in files.items():
        assert sha((LUMA/name).read_bytes()) == entry["sha256"], name
    subprocess.run(["cc","-std=c11","-O3","-Wall","-Wextra","-Werror",LUMA/"luma.c",LUMA/"bench.c",
                    "-o",tmp/"bench"], check=True)
    subprocess.run([tmp/"bench","3840","2160","1"], cwd=tmp, stdout=subprocess.DEVNULL, check=True)
    full = (tmp/"kernel.rgba").read_bytes()
    header, chart = (tmp/"chart.pam").read_bytes().split(b"ENDHDR\n",1)
    assert sha(chart) == prev["sizes"][-1]["src_rgba_sha256"]
    assert sha(full) == prev["sizes"][-1]["dst_rgba_sha256"]
    (tmp/"precomputed.pam").write_bytes(header + b"ENDHDR\n" + full)
    # Nearest-neighbour, at pixel centres. With scale 4, pixel 0 samples source 2.
    small = b"".join(full[i:i+4] for y in range(2,2160,4)
                     for i in range(4*(y*3840+2),4*(y+1)*3840,16))
    crop = b"".join(full[i:i+1024] for i in (4*(y*3840+BOX["x"]) for y in range(BOX["y"],BOX["y"]+256)))
    return {"png":full, "small":small, "crop":crop}


def png_pixels(data, w, h):
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    assert struct.unpack(">IIBBBBB",data[16:29]) == (w,h,8,6,0,0,0)
    offset, chunks = 8, []
    while offset < len(data):
        size, kind = struct.unpack(">I4s",data[offset:offset+8])
        body = memoryview(data)[offset+4:offset+8+size]
        assert zlib.crc32(body) == struct.unpack(">I",data[offset+8+size:offset+12+size])[0]
        if kind == b"IDAT":
            chunks.append(body[4:])
        offset += size+12
    assert offset == len(data) and kind == b"IEND"
    raw = zlib.decompress(b"".join(chunks))
    stride = 4*w+1
    assert len(raw) == h*stride and not any(raw[::stride])
    return b"".join(raw[i+1:i+stride] for i in range(0,len(raw),stride))


class Release:
    def __init__(self, tmp, number, probe=None):
        self.number = number
        abi = ABI[number]
        self.probe = probe
        if probe:
            sdk = ROOT/"sdk"
            self.exe = probe.resolve(strict=True)
            self.info = dict(draft=True,host=sha(self.exe.read_bytes()),client=sha((sdk/"client.py").read_bytes()))
        else:
            release = current_release if number == CURRENT else ROOT / f"out/Cutrans 0.{abi} · 构建 {number}"
            frozen = read(release/"frozen.json")
            assert frozen["version"] == (banner if number==CURRENT else f"Cutrans 0.{abi}.0 ({number})")
            sdk = release / "SDK"
            desktop = release / f"Cutrans 0.{abi}.app/Contents/MacOS/cutrans"
            self.exe = desktop.with_name("cutrans-headless")
            assert sha(self.exe.read_bytes()) == frozen["headless"]
            assert sha(desktop.read_bytes()) == frozen["binary"]
            assert sha((desktop.parents[1]/"Resources/Runtime/libcutrans-llvm.dylib").read_bytes()) == frozen["compiler"]
            assert sha((release/f"Cutrans-SDK-0.{abi}.zip").read_bytes()) == frozen["archive"]
            for item, digest in frozen["sdk"].items():
                assert sha((sdk/item).read_bytes()) == digest, item
            self.info = dict(host=frozen["headless"],desktop=frozen["binary"],sdk=frozen["archive"],
                             client=frozen["sdk"]["client.py"],runtime=frozen["compiler"])
        spec = importlib.util.spec_from_file_location(f"client{number}",sdk/"client.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.Client = module.Client
        if number == CURRENT:
            self.install_services = module.install_services
            self.services = Path(os.environ["CUTRANS_SERVICES"]) if probe else release / "Plugins"
        self.home = tmp/str(number)
        self.home.mkdir()
        self.packages = {}
        media = ROOT / "plugins/src/ct.media" if probe else sdk / ("deps/ct.media" if number == CURRENT else "media")
        for name in ("media","fixture","meter","normal"):
            src = media
            if name != "media":
                src = self.home/name
                src.mkdir()
                key = "fixture/" if name == "fixture" else ""
                # Only the ABI declaration differs between these independent benchmark builds.
                manifest = (LUMA/key/"plugin.json").read_bytes()
                assert json.loads(manifest)["abi"] == ABI[CURRENT]
                manifest = re.sub(rb'("abi":\s*)\d+',rb'\g<1>'+str(abi).encode(),manifest,count=1)
                if number == 83:
                    assert sha(manifest)==read(OLD/"integration.json")["source"][key+"plugin.json"]["sha256"]
                (src/"plugin.json").write_bytes(manifest)
                code = (LUMA/key/"plugin.c").read_bytes()
                (src/"plugin.c").write_bytes((b"#define LUMA_PROFILE 1\n" if name == "meter" else b"") + code)
                if not key:
                    for item in ("luma.c","luma.h"):
                        shutil.copyfile(LUMA/item,src/item)
            out = self.home/(name+".cti")
            cmd = [sys.executable,"-B",sdk/"pack.py",src,out]
            if name != "media":
                cmd.extend(["--lib",media])
            subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL)
            self.packages[name] = sha(out.read_bytes())
        self.info["packages"] = self.packages
        if number in (83,PREVIOUS):
            # Pin both historic releases to the packages actually measured in the last handoff.
            old = read(RECORDS/"perf84/proof/wire35.json")["builds"][str(number)]
            for field in ("host","desktop","sdk","client","packages"):
                assert self.info[field] == old[field], (number,field,self.info[field],old[field])
            self.info["png_sha256"] = old["png_sha256"]


@contextmanager
def session(build, measured):
    name = "meter" if measured else "normal"
    log = build.home/(name+".log")
    home = build.home/("user-"+name)
    c = build.Client(build.exe, home=home, mode="isolated")
    if not build.probe:
        c.env.pop("CUTRANS_RUNTIME", None)
    c.env.pop("CUTRANS_MEDIA_TIMING", None)
    if build.number == CURRENT:
        build.install_services(build.exe, home, build.services, env=c.env, services=["mcp", "encode.png"])
    if measured and build.number != 83:
        c.env["CUTRANS_MEDIA_TIMING"] = "1"
    saved = os.dup(2)
    try:
        with log.open("wb") as sink:
            os.dup2(sink.fileno(),2)
            c.__enter__()
    except BaseException as problem:
        raise RuntimeError(log.read_text()[-1300:]) from problem
    finally:
        os.dup2(saved,2)
        os.close(saved)
    try:
        for pkg in ("media","fixture",name):
            c.call("install", path=str(build.home/(pkg+".cti")))
        space = c.call("blank")["space"]
        def source(filename):
            asset = c.call("asset.import",space=space,path=str(build.home.parent/filename))["id"]
            return c.call("create",space=space,plugin="luma.fixture",values=dict(file=asset))["id"]
        src = source("chart.pam")
        filtered = c.call("create",space=space,plugin="luma.detail",values=dict(source=src))["id"]
        yield Trial(c, build, log, measured, space, filtered, source("precomputed.pam"))
    except BaseException:
        print(log.read_text()[-1300:],file=sys.stderr)
        raise
    finally:
        c.close()


def segmented(c, op, args, *, capture=None):
    rx, tx = c.process.stdout.fileno(), c.process.stdin.fileno()
    start = clock()
    c.serial += 1
    request = dict(jsonrpc="2.0", id=c.serial, method="tools/call", params=dict(name=op,arguments=args))
    line = (json.dumps(request, ensure_ascii=False,allow_nan=False)+"\n").encode()
    assert os.write(tx,line)==len(line)
    first = os.read(rx,1)
    fetched = clock()
    assert first == b"{"
    blocks = [first]
    while True:
        block = os.read(rx,65536)
        if not block:
            raise EOFError("Incomplete MCP message")
        blocks.append(block)
        if block.endswith(b"\n"):
            break
    received = clock()
    wire = b"".join(blocks)
    message = wire.decode()
    joined = clock()
    reply = json.loads(message)
    assert reply["id"] == c.serial and "result" in reply, str(reply)[:300] if "result" not in reply else "id"
    result = reply["result"]
    assert not result.get("isError"), str(result)[:300]
    body = {}
    for item in result["content"]:
        if item["type"]=="text":
            body.update(json.loads(item["text"]))
        elif item["type"]=="image":
            body["image"]=item["data"]
    end = clock()
    if capture is not None:
        capture.write_bytes(wire)
    return body, dict(first_ms=(fetched-start)/1e6,rest_ms=(received-fetched)/1e6,
                      join_utf8_ms=(joined-received)/1e6,json_ms=(end-joined)/1e6,
                      unpacked_ms=(end-start)/1e6,wire_bytes=len(wire))


class Trial:
    def __init__(self, c, build, log, measured, space, filtered, ready):
        self.c,self.build,self.log,self.measured,self.space = c,build,log,measured,space
        self.targets = dict(filtered=filtered, ready=ready)
        self.entries = []
        self.img_hashes = {}

    def sample(self, source, mode, expected, raw=False, frame=None):
        delivery = dict(TARGETS[mode])
        if mode == "file":
            file = self.build.home/"reply.rgba"
            assert not file.exists()
            delivery["path"] = str(file)
        args = dict(space=self.space)
        op = "frame.get" if frame is not None else "observe"
        if frame is not None:
            args.update(frame=frame)
        else:
            args.update(id=self.targets[source], request=SIZE)
            if self.measured:
                args.update(stats=True)
        if delivery:
            args.update(delivery=delivery)
        before = clock()
        if raw:
            response, data = segmented(self.c,op,args)
        else:
            response = self.c.call(op,**args)
            data = {}
        arrived = clock()
        data["call_ms"] = (arrived-before)/1e6
        if mode == "none":
            payload = b""
            assert not any(k in response for k in ("image","rgba","path"))
        elif mode == "file":
            assert response["path"] == str(file) and response["bytes"]==len(expected)
            payload = file.read_bytes()
        else:
            payload = base64.b64decode(response["rgba" if mode=="rgba" else "image"],validate=True)
        got = clock()
        w,h = response["width"], response["height"]
        assert (w,h)=={"small":(960,540),"crop":(256,256)}.get(mode,(3840,2160))
        picture = mode in ("png","small","crop")
        pixels = png_pixels(payload,w,h) if picture else payload
        decoded = clock()
        if mode=="file":
            file.unlink()
        if mode!="none":
            assert pixels == expected, (self.build.number,source,mode)
        if picture:
            digest = sha(payload)
            assert self.img_hashes.setdefault(mode,digest)==digest
        if self.measured and frame is None:
            stats = response["stats"]
            assert stats["renders"]==1+(source=="filtered") and not stats["memoHits"]
            assert stats["bytes"]==3840*2160*4*stats["renders"]
        if self.build.number!=83:
            assert (response["sourceWidth"],response["sourceHeight"])==(3840,2160)
            assert response["frame"] and response["frame"]!=frame
        if self.build.number==CURRENT:
            assert response["backend"] == "cpu"
            data["source_id"] = response["sourceId"]
        data.update(payload_bytes=len(payload), extract_ms=(got-arrived)/1e6,
                    unpack_pixel_ms=(decoded-got)/1e6, to_pixels_ms=(decoded-before)/1e6)
        self.entries.append((source,mode,op,data))
        return data, response.get("frame")

    def trace(self):
        groups = []
        current = {}
        for line in self.log.read_text().splitlines():
            tag,_,content=line.partition(" ")
            if tag=="LUMA_MS":
                w,h,elapsed = content.split()
                assert (int(w),int(h)) == (3840,2160) and "kernel_ms" not in current
                current["kernel_ms"] = float(elapsed)
                if self.build.number==83:
                    groups.append(current)
                    current={}
            if tag in ("CT_SESSION","CT_WIRE","CT_PNG"):
                label = "" if tag=="CT_WIRE" else tag[3:].lower()+"_"
                block = json.loads(content)
                if tag=="CT_PNG":
                    current["png_bytes"] = block["png_bytes"]
                for key,value in block.items():
                    if key.endswith("_ns"):
                        current[label+key[:-3]+"_ms"] = value/1e6
                if tag=="CT_WIRE":
                    groups.append(current)
                    current={}
        rows = self.entries if self.build.number != 83 else [
            e for e in self.entries if e[0]=="filtered" and e[2]=="observe"]
        assert not current and len(groups)==len(rows), (len(groups),len(rows), self.log.read_text()[-550:])
        for group,(source,mode,op,row) in zip(groups,rows):
            assert ("kernel_ms" in group) == (source=="filtered" and op=="observe")
            if self.build.number != 83:
                assert ("png_total_ms" in group) == (mode in ("png","crop","small")), group
                assert (group["session_observe_ms"]==0) == (op=="frame.get"),group
                assert group["wire_ms"]>0
                if "png_total_ms" in group:
                    assert group.pop("png_bytes") == row["payload_bytes"]
                    group["other_delivery_ms"] = group["session_delivery_ms"] - group["png_total_ms"]
                    assert group["other_delivery_ms"] >= 0
            row.update(group)


def timing(rows):
    assert rows
    quantities = {key:dist([r[key] for r in rows]) for key in rows[0] if key.endswith("_ms")}
    assert len({row["payload_bytes"] for row in rows})==1
    return dict(timing=quantities, payload_bytes=rows[0]["payload_bytes"],rows=rows)


def compare(builds, images, runs, measured):
    """Rotate the order of builds, source layers and API probes on every iteration."""
    rows = {b.number:{} for b in builds}
    with ExitStack() as stack:
        live = [stack.enter_context(session(b,measured)) for b in builds]
        for i in range(runs+(1 if measured else 3)):
            for target in (("filtered","ready")[::(-1)**i] if measured else ("filtered",)):
                for probe in ([False,True][::(-1)**(i+(target=="filtered"))] if measured else [False]):
                    for client in live[::(-1)**(i+probe+(target=="filtered"))]:
                        row,_=client.sample(target,"png",images["png"],probe)
                        if i >= (1 if measured else 3):
                            key=target+("_raw" if probe else "_sdk")
                            rows[client.build.number].setdefault(key,[]).append(row)
    for client in live:
        if measured:
            client.trace()
        if client.build.number==83:
            assert client.img_hashes["png"]==read(OLD/"wire.json")["png_sha256"]
        if "png_sha256" in client.build.info:
            assert client.img_hashes["png"]==client.build.info["png_sha256"]
        client.build.info["png_sha256"]=client.img_hashes["png"]
    summary = {n:{k:timing(arm) for k,arm in b.items()} for n,b in rows.items()}
    if len(builds)==2:
        savings = {k:dist([old["call_ms"]-new["call_ms"] for old,new in zip(arm,rows[CURRENT][k])])
                   for k,arm in rows[builds[0].number].items()}
        summary["paired_reduction"]=savings
    return summary


def methods(builds, images, runs):
    """Interleave both frame-capable releases, retaining one independent seed per process."""
    rows = {b.number:{} for b in builds}
    results = {}
    with ExitStack() as stack:
        live = [stack.enter_context(session(b,True)) for b in builds]
        seeds = {t:t.sample("filtered","none",images["png"]) for t in live}
        # Keep the original acquisition live during rereads. Stale metadata
        # would otherwise pass a test that compared only the pixels.
        for i in range(runs+1):
            for j,mode in enumerate(list(TARGETS)[::(-1)**i]):
                image = images.get(mode,images["png"])
                for get in [True,False][::(-1)**i]:
                    for t in live[::(-1)**(j+get)]:
                        seed,frame = seeds[t]
                        row,token = t.sample("filtered",mode,image,frame=frame if get else None)
                        if i:
                            label = ("get_" if get else "observe_")+mode
                            rows[t.build.number].setdefault(label,[]).append(row)
                        if get and t.build.number==CURRENT:
                            assert row["source_id"] == seed["source_id"]
                        if get and mode in ("small","crop"):
                            point=t.c.call("frame.point",space=t.space,frame=token,x=13,y=9)
                            assert (point["x"],point["y"]) == ((54,38) if mode=="small" else (850,462))
                        assert t.c.call("frame.release",space=t.space,frame=token)["released"]
        for t,(initial,frame) in seeds.items():
            assert t.c.call("frame.release",space=t.space,frame=frame)["released"]
            assert not t.c.call("frame.list",space=t.space)["frames"]
            result = results[t.build.number] = dict(seed=initial,digests=t.img_hashes,point_checks=2*(runs+1),
                         bypass_verified=sum(label=="frame.get" for _,_,label,_ in t.entries))
            if t.build.number==CURRENT:
                pool = t.c.call("frame.stats",space=t.space)
                assert pool["frames"]==pool["borrows"]==pool["chargedBytes"]==0, pool
                result["released_pool"] = pool
    for t in live:
        t.trace()
        assert t.img_hashes["png"]==t.build.info["png_sha256"]
        results[t.build.number]["results"] = {k:timing(v) for k,v in rows[t.build.number].items()}
    return results


def run(numbers,runs,tmp,probe=None):
    started = datetime.now(timezone.utc)
    images=reference(tmp)
    builds=[Release(tmp,n,probe) for n in numbers]
    stats = compare(builds,images,runs,True)
    ordinary = compare(builds,images,runs,False)
    delivery = methods([b for b in builds if b.number!=83],images,runs)
    elapsed=(datetime.now(timezone.utc)-started).total_seconds()
    return dict(started=started.isoformat(),elapsed=elapsed,python=sys.version,
                source=sha(Path(__file__).read_bytes()),runs=runs,
                images={k:sha(v) for k,v in images.items()},builds={b.number:b.info for b in builds},
                profiled=stats,ordinary=ordinary,delivery=delivery.get(CURRENT,{}),
                previous_delivery=delivery.get(PREVIOUS,{}),method=[
                    "临时调试程序和开发中 SDK，仅供分段诊断。" if probe else
                    "每个版本单独从该版冻结 SDK 编译同一份 C 内核，输入和输出摘要核对构建 83 原始基线。",
                    "时长单位毫秒。构建和请求顺序交替。统计组预热一次，关闭计时的常规组预热三次。",
                    "profiled 用 LUMA_PROFILE 计时包和 stats=true。每次核对投影调用和零命中。ready 为相同预制 RGBA。",
                    "ordinary 用正常插件，关闭统计与计时。连续同参观察可用缓存，不断言命中。",
                    "sdk 测发行客户端。raw 用独立 stdio 逐次请求，以 os.read(fd,1) 标首字节，raw 仍交付 PNG。",
                    "call_ms 截至取得 SDK 返回。extract_ms 另计 Base64 解码或 file 读回。像素验证独立于 call_ms。",
                    "to_pixels_ms 含 Python PNG 解压与拼行或读文件。无图项不表示已经拿到像素。各段中位数不能直接相加。",
                    "CT_WIRE 包括写入与冲刷，可能与客户端读取重叠。CT_PNG 包含在 CT_SESSION 的 delivery 内。",
                    "复看组只执行一次内核得到原始帧编号。后续 get 每次检查内核无调用，来源仍有效。交替穿插重新观察作为对照。",
                    "最大宽度 960 取等比 960×540，裁片在 (837,453) 取 256×256。两者均核验回到原图的点。",
                    "所有 PNG 核对 CRC32 与解码后的整幅直通 RGBA。颜色透明度逐字节核对独立程序输出。"
                ])


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build",choices=("both","historical",*map(str,ABI)),default="both",
                        help=f"both 比较 {PREVIOUS}/{CURRENT}，historical 比较 83/{CURRENT}")
    parser.add_argument("--runs",type=int,default=9)
    parser.add_argument("--probe",type=Path,help="未冻结的开发版程序，仅用于当前版本自测")
    options=parser.parse_args()
    if not __debug__ or options.runs<1:
        parser.error("需要至少一轮并启用断言")
    if options.probe and options.build!=str(CURRENT):
        parser.error(f"开发版测试请指定 --build {CURRENT}")
    if options.build=="both":
        numbers,filename = [PREVIOUS,CURRENT],"wire36.json"
    elif options.build=="historical":
        numbers,filename = [83,CURRENT],"wire35.json"
    else:
        numbers,filename = [int(options.build)],f"check{options.build}.json"
    dest = Path(os.environ["CUTRANS_PROOF_DIR"])/filename
    if options.probe:
        dest = dest.with_name(f"trial{CURRENT}.json")
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as directory:
        os.environ.update(TMPDIR=directory,CLANG_MODULE_CACHE_PATH=directory+"/modules")
        report=run(numbers,options.runs,Path(directory),options.probe)
    dest.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n")
    for n in numbers:
        for key,summary in report["profiled"][n].items():
            print(n,key,{k:round(v["median_ms"],3) for k,v in summary["timing"].items()})
        print(n,"ordinary",report["ordinary"][n]["filtered_sdk"]["timing"]["call_ms"])
    for n,section in ((PREVIOUS,"previous_delivery"),(CURRENT,"delivery")):
        for key,summary in report[section].get("results",{}).items():
            print(n,key,summary["timing"]["call_ms"])
