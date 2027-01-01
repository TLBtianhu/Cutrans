#!/usr/bin/env python3
"""Check both released portable64 test inputs and derive the timing tables from raw batches."""
import argparse
import json
import os
import sys
from pathlib import Path
from statistics import median

from run import ARM, MAC, X86, HERE, ROOT, KINDS, digest, summary


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read(proof, name, release, local=False):
    suffix = "-mac" if local else ""
    data = json.loads((proof / f"cross-{name}{suffix}.json").read_text())
    source = ROOT / "plugins/src/ct.pan" if name == "pan" else HERE.parent / "packages/portable"
    require(data["sourceSha256"] == digest(source / "plugin.zig"), f"{name} source changed")
    require(data["workloadSha256"] == digest(HERE / f"{name}.c"), f"{name} workload changed")
    require(data["driverSha256"] == digest(HERE / "driver.c") and
            data["benchHeaderSha256"] == digest(HERE / "bench.h"), "Driver changed")
    for filename in ("pack.py", "tools/portable.py"):
        require(data["sdkSha256"][filename] == digest(release / "SDK" / filename), f"{filename} changed")
    require(data["targets"][MAC]["runtimeSha256"] == digest(release / "Runtime/libcutrans-llvm.dylib"),
            "Different Darwin runtime")
    if name == "pan":
        require(data["checkedArchive"] and
                digest(release / "Plugins/ct.pan.cti") == data["portable"]["packageSha256"],
                "Different released ct.pan")
    if local:
        require(set(data["targets"]) == {MAC}, "Unexpected OS in local control")
    else:
        require({MAC, ARM} <= set(data["targets"]) <= {MAC, ARM, X86}, "Missing OS")
    expected_outputs = 23260 if name == "pan" else 66083
    bound = 2e-12 if name == "pan" else 0
    for target, report in data["targets"].items():
        label = f"{name}: {target}"
        trials = report["trials"]
        require(len(trials) >= 2 and summary(trials) == report["steady"], label + " invalid timing data")
        require({next(iter(t["cold"])) for t in trials} == {"portable", "target"}, label + " cold order")
        for t in trials + report.get("bootControls", []):
            require(t["outputsPerKind"] == expected_outputs, label + " output count")
            require(max(t["maxAbsDiffFromFirstMac"], *t["maxAbsDiffFromDirect"].values()) <= bound,
                    label + " numeric mismatch")
            require(t["cold"]["portable"]["bytes"] == data["portable"]["bytes"], label + " input size")
            if target == MAC:
                require(t["system"].startswith("Darwin "), label + " expected Darwin")
                continue
            vm = t["vm"]
            require(vm["exit"] == 0 and vm["rosetta"] == (target == X86) and
                    vm["uname"].startswith("Linux ") and vm["elf"] == target.split("-")[0],
                    label + " unexpected VM")
            for path, expected in {"/portable.bc": data["portable"]["sha256"],
                                   "/target.bc": report["targetBc"]["sha256"],
                                   "/direct.dso": report["directSha256"],
                                   "/probe": report["driverSha256"],
                                   "/lib/libcutrans-llvm.so": report["runtimeSha256"]}.items():
                require(vm["sha256"][path] == expected, label + " " + path)
            if name == "pan":
                require("libm.so.6" in t["cold"]["portable"].get("needed", []), label + " missing libm")
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--proof", type=Path, default=os.getenv("CUTRANS_PROOF_DIR"))
    sys.path.insert(0, str(ROOT / "tools"))
    from freeze import release as current_release
    parser.add_argument("--release", type=Path, default=current_release)
    args = parser.parse_args()
    if not args.proof:
        parser.error("Provide --proof or CUTRANS_PROOF_DIR")
    pan, gain = (read(args.proof, name, args.release) for name in ("pan", "gain"))
    require({k: v["runtimeSha256"] for k, v in pan["targets"].items()} ==
            {k: v["runtimeSha256"] for k, v in gain["targets"].items()}, "Runtime changed between tests")
    for name, data in (("pan", pan), ("gain", gain)):
        if (args.proof / f"cross-{name}-mac.json").exists():
            local = read(args.proof, name, args.release, True)
            mac = local["targets"][MAC]
            require(local["portable"] == data["portable"] and mac["targetBc"] == data["targets"][MAC]["targetBc"],
                    "Local control uses different bitcode")
            require(mac["trials"][0]["outputSha256"] == data["targets"][MAC]["trials"][0]["outputSha256"],
                    "Local control output mismatch")
            if name == "gain":
                require(mac["lastGainLoop"]["direct"]["imageSha256"] == mac["directSha256"],
                        "Inspected a different gain image")
            data["targets"]["Mac 单独复测"] = mac
    for name, data in (("ct.pan", pan), ("增益", gain)):
        print(f"## {name}　{data['portable']['bytes']} 字节\n")
        print(f"位码 SHA-256 为 `{data['portable']['sha256']}`。\n")
        print("|环境|用例|便携 ns|平台包 ns|直接 Zig ns|便携 / 直接|便携 / 平台包|")
        print("|---|---|---:|---:|---:|---:|---:|")
        for target, report in data["targets"].items():
            label = "Linux Rosetta" if target == X86 else target
            for case, stats in report["steady"].items():
                medians = "|".join(f"{stats[k]['nsPerCall']['median']:.3f}" for k in KINDS)
                print(f"|{label}|{case}|{medians}|{stats['portableOverDirect']['median']:.3f}|"
                      f"{stats['portableOverTarget']['median']:.3f}|")
        print("\n|环境|结果数|最大跨系统绝对差|加载后端 ms|首个库为便携时 ms|首个库为平台包时 ms|")
        print("|---|---:|---:|---:|---:|---:|")
        for target, report in data["targets"].items():
            label = "Linux Rosetta" if target == X86 else target
            rows = report["trials"]
            diff = max(t["maxAbsDiffFromFirstMac"] for t in rows)
            load = median(t["backendLoadNs"] for t in rows) / 1e6
            first = [median(t["cold"][kind]["totalNs"] for t in rows if next(iter(t["cold"])) == kind)
                     / 1e6 for kind in ("portable", "target")]
            print(f"|{label}|{rows[0]['outputsPerKind']}|{diff:.3g}|{load:.3f}|{first[0]:.3f}|{first[1]:.3f}|")
        arm = data["targets"][ARM]
        if "bootControls" in arm:
            wait = median(t["kernelRandom"]["prewaitNs"] for t in arm["trials"]) / 1e6
            controls = "、".join(f"{next(iter(t['cold'].values()))['linkNs'] / 1e6:.3f}"
                                 for t in arm["bootControls"])
            print(f"\nARM64 Linux 在装入后端前等随机源的中位数为 {wait:.3f} ms。"
                  f"省略这一步时，两次冷启动的首次链接各用 {controls} ms。")
        print("\n|环境|正式轮数|宿主 CPU 忙碌范围|起止看到编译器的轮数|")
        print("|---|---:|---:|---:|")
        for target, report in data["targets"].items():
            label = "Linux Rosetta" if target == X86 else target
            rows = report["trials"]
            busy = [t["hostBusyPercent"] for t in rows if t["hostBusyPercent"] is not None]
            compilers = sum(bool(t["compilersBeforeLaunch"] or t["compilersAfterReturn"]) for t in rows)
            print(f"|{label}|{len(rows)}|{min(busy):.2f}%–{max(busy):.2f}%|{compilers}|")
        print()


if __name__ == "__main__":
    main()
