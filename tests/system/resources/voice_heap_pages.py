"""Control allocation policy in an isolated copy of the GSV native interface.

A fresh command-line process calls the frozen voice library for each threshold.
This is an allocator experiment, not a substitute for signed application tests.
"""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import tempfile


PROBE = r"""
#include <assert.h>
#include <dlfcn.h>
#include <stdbool.h>
#include <stdlib.h>
#include <stdio.h>
#include <sys/mman.h>
#include <sys/resource.h>
#include <unistd.h>
#include <time.h>
#include <libproc.h>
#include "Cutrans.h"

struct Request {
    float *voice;
    size_t frames;
    char *said, *said_language, *text, *language;
    double speed;
    unsigned seed, fine;
    void *notify, *user;
};
struct Block { void *p; size_t n; bool pages; };
struct Map { struct Block blocks[65536]; size_t live, requests, mmaps; };
static struct Map engine, job;
static size_t threshold;

static void *take(void *context, size_t n, size_t align) {
    struct Map *m = context;
    assert(n > 0 && m->live < 65536 && align <= (size_t)getpagesize());
    const bool pages = threshold && n >= threshold;
    void *p = NULL;
    if (pages) {
        p = mmap(NULL, n, PROT_READ|PROT_WRITE, MAP_PRIVATE|MAP_ANON, -1, 0);
        assert(p != MAP_FAILED);
        m->mmaps++;
    } else if (align <= 16) {
        p = malloc(n);
    } else {
        assert(posix_memalign(&p, align, n) == 0);
    }
    assert(p && (uintptr_t)p % align == 0);
    m->blocks[m->live++] = (struct Block){p, n, pages};
    m->requests++;
    return p;
}
static void *ticket(void *context, size_t n, uint32_t kind) {
    return take(context, 1, 1);
}
static void give(void *context, void *p) {
    struct Map *m = context;
    if (!p) return;
    for (size_t i=m->live; i; i--) {
        const struct Block b = m->blocks[i-1];
        if (b.p != p) continue;
        if (b.pages) assert(munmap(p,b.n) == 0);
        else free(p);
        m->blocks[i-1] = m->blocks[--m->live];
        return;
    }
    abort();
}
static void measure(const char *label) {
    struct rusage_info_v4 usage;
    assert(proc_pid_rusage(getpid(), RUSAGE_INFO_V4, (rusage_info_t*)&usage) == 0);
    printf("\"%s\":%llu,", label, (unsigned long long)usage.ri_phys_footprint);
}
int main(int argc, char **argv) {
    assert(argc == 9);
    threshold = strtoul(argv[1],NULL,10);
    static float pcm[480000];
    FILE *in = fopen(argv[2],"rb");
    assert(in);
    size_t frames = fread(pcm, sizeof(float), 480000, in);
    assert(feof(in) && frames > 144000);
    fclose(in);
    struct Request r = {pcm, frames, argv[3], "zh", argv[8], "zh", 1, 42, 0, NULL, NULL};
    CTMemory pool = {&engine,take,give,ticket,NULL,NULL}, scratch = {&job,take,give,ticket,NULL,NULL};
    void *lib = dlopen(argv[4],RTLD_LOCAL|RTLD_NOW);
    assert(lib);
    void *(*openEngine)(char *, char *, CTMemory *, bool *) = dlsym(lib,"ct_voice_open");
    int (*speak)(void *, CTMemory *, struct Request *, float **, size_t *) = dlsym(lib,"ct_voice_speak");
    void (*closeEngine)(void *) = dlsym(lib,"ct_voice_close");
    assert(openEngine && speak && closeEngine);
    printf("{\"threshold\":%zu,", threshold);
    measure("before");
    bool exhausted = false;
    const uint64_t started = clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW);
    void *instance = openEngine(argv[5], NULL, &pool, &exhausted);
    assert(instance && !exhausted);
    const int repeat = atoi(argv[7]);
    FILE *f = fopen(argv[6],"wb");
    assert(f && repeat > 0);
    size_t framesOut = 0;
    printf("\"timesNs\":[");
    for(int i=0;i<repeat;i++) {
        float *out = NULL; size_t n = 0;
        const uint64_t from = i ? clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW) : started;
        assert(speak(instance,&scratch,&r,&out,&n) == 0 && n && out);
        printf("%s%llu", i ? "," : "", (unsigned long long)(clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW)-from));
        if (i) assert(n == framesOut);
        framesOut = n;
        assert(fwrite(out,sizeof(float),n,f) == n);
        give(&job,out);
        assert(!job.live);
    }
    printf("],");
    measure("generated");
    fclose(f);
    closeEngine(instance);
    assert(!job.live && !engine.live);
    measure("closed");
    dlclose(lib);
    measure("unloaded");
    printf("\"requests\":%zu,\"maps\":%zu,\"samples\":%zu}\n",engine.requests+job.requests,engine.mmaps+job.mmaps,framesOut);
    return 0;
}
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", required=True, type=Path)
    parser.add_argument("--models", required=True, type=Path)
    parser.add_argument("--library", type=Path, help="use this test library and its adjacent ONNX runtime")
    parser.add_argument("--repeat", type=int, default=1, help="runs per instance, including the first cold call")
    parser.add_argument("--line", default="大家好，欢迎来到海边。", help="Mandarin target sentence")
    parser.add_argument("--kib", type=int, nargs="+", default=[0, 1024, 256, 256, 1024, 0])
    parser.add_argument("--label", default="voice-pages")
    args = parser.parse_args()
    d = args.release.resolve()
    root, = (d / "Packages/ct.speech.samples").glob("*/files/AISHELL-3/aishell3_0011")
    lib, = (d / "Packages/ct.speech.gsv5").glob("*/files/libcutrans-voice.dylib")
    if args.library:
        lib = args.library.resolve()
    if args.repeat < 1 or min(args.kib) < 0 or not args.line.strip():
        parser.error("repeat must be positive, thresholds nonnegative, and the target line nonempty")
    sample = json.loads((root / "voice.json").read_text())["samples"][0]
    source = root / sample["path"]
    assert sha256(source.read_bytes()).hexdigest() == sample["sha256"]
    report = dict(voice=sha256(lib.read_bytes()).hexdigest(), sample=sample["sha256"],
                  script=sha256(Path(__file__).read_bytes()).hexdigest(), line=args.line,
                  onnx=sha256(lib.with_name("libonnxruntime.dylib").read_bytes()).hexdigest(), trials=[])
    assert Path(args.label).name == args.label
    dest = Path(os.environ["CUTRANS_PROOF_DIR"]) / (args.label + ".json")
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        t = Path(tmp)
        env = dict(os.environ, HOME=tmp, TMPDIR=tmp + "/", CFFIXED_USER_HOME=tmp)
        env = {k: v for k, v in env.items() if not k.startswith("Malloc")}
        subprocess.run(["clang","-O2","-I",d/"SDK/api","-x","c","-","-o",t/"measure"],
                       input=PROBE.encode(), cwd=t, check=True, env=env)
        subprocess.run(["ffmpeg","-v","error","-i",source,"-ac","1","-ar","48000",
                        "-f","f32le",t/"pcm"], cwd=t, check=True, env=env)
        for kib in args.kib:
            data = subprocess.check_output([t/"measure", str(kib * 1024), t/"pcm", sample["text"],
                                            lib, args.models.resolve()/"speech", t/"out", str(args.repeat), args.line],
                                           cwd=t, env=env, timeout=90)
            row = json.loads(data)
            raw = (t/"out").read_bytes()
            width = row["samples"] * 4
            assert len(raw) == args.repeat * width
            row["outputs"] = [sha256(raw[i:i+width]).hexdigest() for i in range(0,len(raw),width)]
            row["sha256"] = row["outputs"][0]
            print(kib, round(row["unloaded"]/2**20,2), row["maps"], row["sha256"][:14], flush=True)
            report["trials"].append(row)
            dest.write_text(json.dumps(report,indent=2)+"\n")
    assert len({k for row in report["trials"] for k in row["outputs"]}) == 1, "different raw outputs"


if __name__ == "__main__":
    main()
