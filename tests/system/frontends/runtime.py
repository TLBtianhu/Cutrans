"""Exercise serve, raw run and installed MCP peers with a clean profile.

Use --sdk to also compile and launch an AppKit frontend twice, from a
separate process with no GUI or MCP presentation service installed.
"""
import argparse
import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
import select
import shutil
import subprocess
import sys
import tempfile
import time


WINDOW = r"""
#include "Frontend.h"
#import <AppKit/AppKit.h>
#include <poll.h>
CTV ct_service(CT *c, CTV input) {
    const CTEndpoint *endpoint = ct_endpoint(c,input);
    CTV args = c->get(input,"args");
    if (!endpoint || c->count(args)!=2) return c->fail(c,"missing endpoint or arguments");
    @autoreleasepool {
        char *line = ct_exchange(endpoint,c->text(c->at(args,0)));
        if (!line) return c->fail(c,"disconnected");
        NSData *data = [NSData dataWithBytesNoCopy:line length:strlen(line) freeWhenDone:YES];
        NSDictionary *view = [NSJSONSerialization JSONObjectWithData:data options:0 error:NULL];
        if (![view[@"attached"] boolValue]) return c->fail(c,"cannot attach");
        NSApplication *app = [NSApplication sharedApplication];
        [app setActivationPolicy:NSApplicationActivationPolicyAccessory];
        [app finishLaunching];
        NSWindow *w = [[NSWindow alloc] initWithContentRect:NSMakeRect(44,60,360,116)
             styleMask:NSWindowStyleMaskTitled backing:NSBackingStoreBuffered defer:NO];
        w.releasedWhenClosed = NO;
        w.title = @"Cutrans";
        NSBox *sheet = [[NSBox alloc] initWithFrame:w.contentView.bounds];
        sheet.boxType = NSBoxCustom;
        sheet.borderWidth = 0;
        sheet.titlePosition = NSNoTitle;
        sheet.fillColor = NSColor.controlBackgroundColor;
        [w.contentView addSubview:sheet];
        NSTextField *path = [NSTextField labelWithString:[NSString stringWithFormat:@"%@    /    %@    /    %@",
                            view[@"space"],view[@"observer"],view[@"viewId"]]];
        path.textColor = NSColor.secondaryLabelColor;
        path.frame = NSMakeRect(24,76,320,18);
        [w.contentView addSubview:path];
        NSTextField *clock = [NSTextField labelWithString:[NSString stringWithFormat:@"%.3f s", [view[@"position"][@"t"] doubleValue]]];
        clock.font = [NSFont monospacedDigitSystemFontOfSize:32 weight:NSFontWeightMedium];
        clock.frame = NSMakeRect(24,22,320,46);
        [w.contentView addSubview:clock];
        [w orderBack:nil];
        [w display];
        NSView *v = w.contentView;
        NSBitmapImageRep *bitmap = [v bitmapImageRepForCachingDisplayInRect:v.bounds];
        [v cacheDisplayInRect:v.bounds toBitmapImageRep:bitmap];
        NSData *png = [bitmap representationUsingType:NSBitmapImageFileTypePNG properties:@{}];
        NSString *file = [NSString stringWithUTF8String:c->text(c->at(args,1))];
        if (!w.visible || ![png writeToFile:file atomically:YES]) return c->fail(c,"window not visible");
        puts(line);
        fflush(stdout);
        // Keep the window alive until the test confirms its mount separately.
        struct pollfd control = {.fd=STDIN_FILENO, .events=POLLIN};
        while (poll(&control,1,0)==0) {
            NSEvent *event = [app nextEventMatchingMask:NSEventMaskAny
                untilDate:[NSDate dateWithTimeIntervalSinceNow:0.015]
                inMode:NSDefaultRunLoopMode dequeue:YES];
            if (event) [app sendEvent:event];
        }
        [w close];
    }
    return c->object(c);
}
"""


def appkit(config, owner, key, settings, tmp):
    sdk = tmp / "SDK"
    shutil.copytree(config.sdk, sdk)
    folder = tmp / "test.window"
    folder.mkdir()
    manifest = dict(name=folder.name, abi=46, title="独立窗口", services=["frontend"],
                    frameworks=["AppKit", "Foundation"])
    (folder / "plugin.json").write_text(json.dumps(manifest))
    (folder / "plugin.m").write_text(WINDOW)
    cti = tmp / "test.window.cti"
    subprocess.run([sys.executable, "-B", sdk / "pack.py", folder, cti], check=True, timeout=90, **settings)
    owner.call("install", path=str(cti))
    command = json.dumps(dict(op="view.attach", args=key))
    report = []
    for index in range(2):
        shot = tmp / f"window-{index}.png"
        env = dict(settings["env"], PATH="/usr/bin/not-available", DEVELOPER_DIR="/not-available")
        with subprocess.Popen([config.host, "frontend", folder.name, command, shot], cwd=tmp, env=env,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as window:
            try:
                assert select.select([window.stdout], [], [], 20)[0], "frontend timeout"
                line = window.stdout.readline()
                assert line, window.poll()
                view = json.loads(line)
                assert view["position"]["t"] == 31 and view["connections"] == 1
                assert owner.call("view.list", **key)["views"][0]["connections"] == 1
                assert shot.stat().st_size > 1000
                shutil.copyfile(shot, Path(os.environ["CUTRANS_PROOF_DIR"]) / f"runtime37-{index}.png")
                window.communicate(b"\n", timeout=10)
                assert window.returncode == 0
                report.append(dict(pid=window.pid, generation=view["generation"], t=view["position"]["t"]))
            finally:
                if window.poll() is None:
                    window.kill()
                    window.wait()
        deadline = time.monotonic() + 2
        while owner.call("view.list", **key)["views"][0]["connections"]:
            assert time.monotonic() < deadline
            time.sleep(.01)
    return report


class Peer:
    def __init__(self, launch, *mode):
        self.p = subprocess.Popen([launch["exe"], *mode], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, **launch["settings"])

    def __enter__(self):
        return self

    def __exit__(self, *_):
        try:
            self.p.stdin.close()
            code = self.p.wait(timeout=15)
            assert code == 0, code
        finally:
            if self.p.poll() is None:
                self.p.kill()
                self.p.wait()
            self.p.stdout.close()

    def send(self, value):
        self.p.stdin.write(json.dumps(value).encode() + b"\n")
        self.p.stdin.flush()
        assert select.select([self.p.stdout], [], [], 15)[0], value
        reply = self.p.stdout.readline()
        assert reply, (self.p.poll(), value)
        return json.loads(reply)

    def call(self, op, **args):
        reply = self.send(dict(op=op, args=args))
        assert "err" not in reply, reply
        return reply


def check(config, tmp):
    settings = dict(cwd=tmp, env=dict(os.environ, CUTRANS_HOME=str(tmp / "profile"),
                    HOME=str(tmp), CFFIXED_USER_HOME=str(tmp), TMPDIR=str(tmp) + "/"))
    settings["env"].pop("CUTRANS_PROVIDERS", None)
    if config.runtime:
        settings["env"]["CUTRANS_RUNTIME"] = str(config.runtime)
    launch = dict(settings=settings, exe=config.host)
    sample = tmp / "素材.bin"
    sample.write_bytes(b"\x00\x01\x02")
    report = dict(executable=hashlib.sha256(config.host.read_bytes()).hexdigest())

    def must_fail(*mode):
        result = subprocess.run([config.host, *mode], capture_output=True, timeout=10,
                                input=b'{"op":"env.list"}\n', **settings)
        assert result.returncode != 0 and not result.stdout, result

    must_fail("run", "--attach")
    must_fail("mcp", "--attach")
    with Peer(launch, "serve") as owner:
        assert owner.call("service.list")["services"] == []
        must_fail("serve")
        owner.call("env.create", environment="夜航")
        space = owner.call("open", environment="夜航")["space"]
        key = dict(space=space, observer="author", viewId="stage")
        # A peer waiting for the rest of its request cannot hold a session lock.
        with ExitStack() as stack:
            clients = [stack.enter_context(Peer(launch, "run", "--attach")) for _ in range(6)]
            incomplete = stack.enter_context(Peer(launch, "run", "--attach"))
            incomplete.p.stdin.write(b'{"op":"env.list"')
            incomplete.p.stdin.flush()
            first = clients[0].call("view.create", **key, position={"t": 12.5})
            assert first["connections"] == 1

            def attach(peer):
                assert peer.call("open", environment="夜航")["space"] == space
                result = peer.call("view.attach", **key, _client="spoof")
                assert result["position"]["t"] == 12.5
                # Concurrent import proposals can contend for the same next
                # ID. Retry only a rejected proposal, never an absent reply.
                for attempt in range(len(clients)):
                    answer = peer.send(dict(op="asset.import", args=dict(space=space, path=str(sample))))
                    if "id" in answer:
                        return answer["id"], attempt
                    assert answer["err"] == "StaleRevision", answer
                raise AssertionError("no progress importing an independent asset")

            with ThreadPoolExecutor(len(clients)) as pool:
                results = list(pool.map(attach, clients))
            ids = [item for item, _ in results]
            report["import_conflicts"] = sum(attempt for _, attempt in results)
            assert len(set(ids)) == len(clients)
            shared = owner.call("view.list", **key)["views"][0]
            assert shared["connections"] == len(clients) and not shared["attached"]
            report["concurrent_raw_connections"] = len(clients)
            new = clients[1].call("view.update", **key, position={"t": 31}, generation=shared["generation"])
            stale = clients[2].send(dict(op="view.update", args=dict(key, generation=first["generation"], position={"t": 10})))
            assert stale["err"] == "StaleView", stale
            incomplete.p.stdin.write(b'}\n')
            incomplete.p.stdin.flush()
            assert select.select([incomplete.p.stdout], [], [], 10)[0]
            assert json.loads(incomplete.p.stdout.readline())["spaces"][0]["space"] == space

        left = owner.call("view.list", **key)["views"][0]
        assert left["connections"] == 0 and left["generation"] == new["generation"]
        report["without_clients"] = left
        owner.call("folder.set", space=space, name="全部素材", ids=ids)
        if config.sdk:
            report["windows"] = appkit(config, owner, key, settings, tmp)
        with Peer(launch, "run", "--attach") as raw, Peer(launch, "mcp", "--attach") as mcp:
            resumed = raw.call("view.attach", **key)
            assert resumed["position"]["t"] == 31 and resumed["connections"] == 1
            assert raw.call("state", space=space)["folders"] == {"全部素材": ids}
            ping = dict(jsonrpc="2.0", id=1, method="ping")
            assert mcp.send(ping)["error"]["code"] == -32000
            raw.call("install", path=str(config.mcp))
            assert mcp.send(ping)["result"] == {}
            result = mcp.send(dict(ping, method="tools/call", params=dict(name="view.attach", arguments=key)))
            mounted = json.loads(result["result"]["content"][0]["text"])
            assert mounted["connections"] == 2 and mounted["position"]["t"] == resumed["position"]["t"], mounted
            raw.call("plugin.set", plugin="ct.mcp", enabled=False)
            assert mcp.send(ping)["error"]["code"] == -32000
            raw.call("plugin.set", plugin="ct.mcp", enabled=True)
            assert mcp.send(ping)["result"] == {}
            report["mcp_hot_enable"] = True
        # Do not explicitly flush. EOF must drain the last committed write.
        final = owner.call("folder.set", space=space, name="收尾", ids=ids[:1])
    must_fail("run", "--attach")
    idle = None
    try:
        with Peer(launch, "serve") as owner:
            space = owner.call("open", environment="夜航")["space"]
            assert owner.call("view.list", space=space)["views"] == []
            assert owner.call("state", space=space)["folders"] == {"全部素材": ids, "收尾": ids[:1]}
            status = owner.call("env.status", space=space)
            assert status["savedRevision"] == final["revision"] and not status["pending"], status
            report["reopened"] = status
            # Keep a client connected with its input open across owner EOF.
            idle = subprocess.Popen([config.host, "run", "--attach"], stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, **settings)
            idle.stdin.write(b'{"op":"env.list"}\n')
            idle.stdin.flush()
            assert select.select([idle.stdout], [], [], 10)[0]
            assert json.loads(idle.stdout.readline())["spaces"][0]["space"] == space
        code = idle.wait(timeout=10)
        assert code != 0 and b"DesktopDisconnected" in idle.stderr.read()
        report["owner_stops_idle_peer"] = True
    finally:
        if idle:
            if idle.poll() is None:
                idle.kill()
            idle.communicate()
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", type=lambda p: Path(p).resolve(), required=True)
    parser.add_argument("--runtime", type=lambda p: Path(p).resolve())
    parser.add_argument("--sdk", type=lambda p: Path(p).resolve(), help="Also build and mount a native AppKit window twice")
    parser.add_argument("--mcp", type=lambda p: Path(p).resolve(), required=True)
    cfg = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        report = check(cfg, Path(tmp))
    result = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    (Path(os.environ["CUTRANS_PROOF_DIR"]) / "runtime37.json").write_text(result)
    print(result)
