"""Run in a managed task after tests/system/playback/prerender.py --width 3840. No timed hashes."""
import argparse
import json
import os
from pathlib import Path
import shutil
from statistics import median
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from playback.prerender import HERE, MODES, ROOT, pixels, seed, sha
from service_fixture import prepare_services

sys.path.insert(0, str(ROOT/"tools"))
from freeze import app, compiler, embedded, headless, release, verify


def summary(rows):
    waits = sorted((r["delivered"]-r["issued"])/1e6 for r in rows)
    late = [(r["delivered"]-r["deadline"])/1e6 for r in rows]
    return dict(frames=len(rows), on_time=sum(x<=0 for x in late),
                first_wait=(rows[0]["delivered"]-rows[0]["issued"])/1e6,
                first_lag=late[0], end_lag=late[-1], worst_lag=max(late),
                wait_median=median(waits), wait_p95=waits[(len(waits)*95+99)//100-1])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--reference", type=Path, required=True, help="Existing full prerender33-3840 report")
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--driver", type=Path, help="Already built frame_clock.zig inside this task")
    args = parser.parse_args()
    old = json.loads(args.reference.read_bytes())
    verify()
    sdk = release/"SDK"
    sys.path.insert(0, str(sdk))
    from client import Client
    host = release/app/headless
    runtime = release/embedded/compiler
    assert sha(host.read_bytes())==old["host"] and sha(runtime.read_bytes())==old["runtime"]
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        folder = Path(tmp)
        driver = args.driver.resolve() if args.driver else folder/"timing88"
        if args.driver:
            assert driver.is_relative_to(Path(os.environ["CUTRANS_TASK_DIR"]))
        else:
            subprocess.run(["zig", "build-exe", "-O", "safe", "--dep", "session",
                            "-Mroot=tests/system/performance/frame_clock.zig", "-O", "safe", "-lc", "-framework", "AudioToolbox",
                            "-Msession=src/host/session.zig", "-femit-bin="+str(driver)], check=True, cwd=ROOT)
        env = dict(os.environ, HOME=tmp, CFFIXED_USER_HOME=tmp, TMPDIR=tmp+"/", CUTRANS_RUNTIME=str(runtime), LC_ALL="C")
        home = folder/"seed"
        prepare_services(host,home,env=env)
        def client(path):
            c=Client(host,mode="isolated")
            c.env=dict(env,CUTRANS_HOME=str(path),CUTRANS_PROJECTION_CACHE="0")
            return c
        packages={name:release/"Plugins"/(name+".cti") for name in ("ct.media","ct.decode","ct.decode.video")}
        grade = folder/"bench.grade.cti"
        subprocess.run([sys.executable,"-B",sdk/"pack.py",HERE/"prerender33",grade,"--lib",sdk/"deps/ct.media"],
                       env=env,cwd=tmp,check=True)
        packages["bench.grade"]=grade
        checksums={k:sha(v.read_bytes()) for k,v in packages.items()}
        assert checksums==old["fixture"], (checksums,old["fixture"])
        src,dst,movie=seed(folder,shutil.which("ffmpeg"),client(home),packages,3840)
        assert movie["sha256"]==old["movie"]["sha256"] and [src,dst]==old["ids"]
        report=dict(host=old["host"],fixture=checksums,movie=movie,driver=sha(driver.read_bytes()),
                    full_report=sha(args.reference.read_bytes()),trials=[])
        expected={}
        for n in range(args.rounds):
            for mode in MODES[n%3:]+MODES[:n%3]:
                path=shutil.copytree(home,folder/f"t{n}-{mode}")
                start=time.time()
                row=json.loads(subprocess.check_output([driver,mode,str(dst)],cwd=tmp,timeout=25,
                        env=dict(env,CUTRANS_HOME=str(path),CUTRANS_PROJECTION_CACHE="0" if mode=="demand" else "1")))
                rows=row["rows"]
                assert len(rows)==120
                for tick,digest in zip(row["probes"],row["digests"]):
                    assert expected.setdefault(tick,digest)==digest
                row.update(mode=mode,round=n+1,epoch_start=start,epoch_end=time.time(),
                           cold=summary(rows[:60]),warm=summary(rows[60:]))
                report["trials"].append(row)
                print(mode,n+1,row["cold"]["on_time"],row["warm"]["on_time"],
                      round(row["cold"]["first_wait"],1),round(row["warm"]["worst_lag"],2),flush=True)
        with client(shutil.copytree(home,folder/"mcp")) as c:
            s=c.call("open",environment="video")["space"]
            for tick,digest in expected.items():
                picture=c.call("observe",space=s,id=dst,request=dict(t=tick/30,width=3840,height=2160))
                assert sha(pixels(picture))==digest,tick
        report["mcp"]=expected
        report["totals"]={}
        for mode in MODES:
            trials=[x for x in report["trials"] if x["mode"]==mode]
            report["totals"][mode]={}
            for label,slice_ in (("cold",slice(0,60)),("warm",slice(60,120))):
                info=summary([r for x in trials for r in x["rows"][slice_]])
                info["by_round"]=[x[label]["on_time"] for x in trials]
                report["totals"][mode][label]=info
        (proof/"timing88.json").write_text(json.dumps(report,indent=2)+"\n")
        print("Independent MCP matched frames", sorted(expected))


if __name__=="__main__":
    main()
