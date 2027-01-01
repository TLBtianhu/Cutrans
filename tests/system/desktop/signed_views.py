"""Exercise observer handover through the frozen NanoUI and headless programs.

Run with python3 -B tools/dev_task.py run TASK -- python3 -B tests/system/desktop/signed_views.py
after publishing the service packages. Keep the GUI and MCP service sets identical
throughout the five trials. Individual scripts create their own isolated users.
"""
from datetime import datetime
import os
from pathlib import Path
import subprocess
import sys
import time

SYSTEM = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SYSTEM.parents[1] / "tools"))
from freeze import app, binary, compiler, headless, release, save, sha, verify


def main():
    seal = verify()
    report = {k: seal[k] for k in ("version", "binary", "headless", "compiler", "archive")}
    services = release / "Plugins"
    report["serviceIndex"] = sha(services / "index.json")
    report["tests"] = {}
    path = Path(os.environ["CUTRANS_PROOF_DIR"]) / "signed-views.json"
    shared = ["--host", release / app / headless, "--desktop", release / app / binary,
              "--runtime", release / "Runtime" / compiler, "--services", services,
              "--sdk", release / "SDK"]
    for case in ("views/shared_capture", "desktop/handover", "desktop/routes",
                 "desktop/surfaces", "frontends/layout"):
        arguments = [release, services] if case == "frontends/layout" else shared
        script = SYSTEM / (case + ".py")
        result = dict(start=datetime.now().astimezone().isoformat(timespec="seconds"), sha256=sha(script))
        start = time.monotonic()
        print(case, flush=True)
        code = subprocess.run([sys.executable, "-B", script, *arguments]).returncode
        result.update(seconds=round(time.monotonic() - start, 3), returncode=code)
        report["tests"][case] = result
        save(path, report)
        if code or sha(script) != result["sha256"]:
            raise SystemExit(f"{case} 未通过或脚本已修改，请查看任务日志")
    if seal != verify() or sha(services / "index.json") != report["serviceIndex"]:
        raise SystemExit("测试过程中宿主、SDK 或服务包目录发生变化")
    print("签名界面与观察者交接通过", path)


if __name__ == "__main__":
    main()
