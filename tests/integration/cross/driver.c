// No host, plugin SDK or system compiler is required on the destination.
// Load the same four functions used by the host, compile BC and link locally.
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "bench.h"
#include "Backend.h"
#include <dlfcn.h>
#include <string.h>
#include <sys/utsname.h>
#include <time.h>
#include <unistd.h>
#ifdef __linux__
#include <errno.h>
#include <link.h>
#include <sys/random.h>
#endif

static uint64_t nanos(void) {
    struct timespec t;
    CHECK(!clock_gettime(CLOCK_MONOTONIC, &t));
    return (uint64_t)t.tv_sec * 1000000000 + t.tv_nsec;
}

static void *load(const char *path) {
    void *handle = dlopen(path, RTLD_LOCAL | RTLD_NOW);
    if (!handle) fprintf(stderr, "%s: %s\n", path, dlerror());
    CHECK(handle);
    return handle;
}

void *symbol(void *handle, const char *name) {
    void *result = dlsym(handle, name);
    if (!result) fprintf(stderr, "%s: %s\n", name, dlerror());
    CHECK(result);
    return result;
}

static CTIR read_bc(const char *path) {
    FILE *f = fopen(path, "rb");
    CHECK(f && !fseek(f, 0, SEEK_END));
    long size = ftell(f);
    CHECK(size > 0 && !fseek(f, 0, SEEK_SET));
    void *data = malloc(size);
    CHECK(data && fread(data, 1, size, f) == (size_t)size);
    CHECK(!fclose(f));
    return (CTIR){ data, (size_t)size };
}

static void *compile(void *backend, int index, const char *input) {
    __typeof__(&ct30_inspect) inspect = symbol(backend, "ct30_inspect");
    __typeof__(&ct30_compile) emit = symbol(backend, "ct30_compile");
    __typeof__(&ct30_dylib) link_image = symbol(backend, "ct30_dylib");
    char error[4096], names[65536];
    const char *object = index == PORTABLE ? "./portable.o" : "./target.o";
    const char *image = index == PORTABLE ? "./portable.dso" : "./target.dso";
    CTIR bc = read_bc(input);
    uint64_t t = nanos();
    if (!inspect(bc, names, sizeof names, error, sizeof error)) goto fail;
    uint64_t after_inspect = nanos();
    if (!emit(bc, NULL, 0, object, error, sizeof error)) goto fail;
    uint64_t after_emit = nanos();
    if (!link_image(object, image, error, sizeof error)) goto fail;
    uint64_t after_link = nanos();
    void *handle = load(image);
    uint64_t done = nanos();
    printf("compile %d %zu %" PRIu64 " %" PRIu64 " %" PRIu64 " %" PRIu64 "\n",
           index, bc.size, after_inspect - t, after_emit - after_inspect,
           after_link - after_emit, done - after_link);
#ifdef __linux__
    // Read DT_NEEDED from the loaded image. A successful dlsym alone can
    // also mean the driver or another library happened to import libm.
    struct link_map *map;
    CHECK(!dlinfo(handle, RTLD_DI_LINKMAP, &map));
    const char *strings = NULL;
    for (ElfW(Dyn) *d = map->l_ld; d->d_tag != DT_NULL; ++d)
        if (d->d_tag == DT_STRTAB) strings = (const char *)d->d_un.d_ptr;
    CHECK(strings);
    for (ElfW(Dyn) *d = map->l_ld; d->d_tag != DT_NULL; ++d)
        if (d->d_tag == DT_NEEDED) printf("needed %d %s\n", index, strings + d->d_un.d_val);
#endif
    free((void *)bc.data);
    return handle;
fail:
    fprintf(stderr, "%s: %s\n", input, error);
    exit(1);
}

int main(int argc, char **argv) {
    CHECK(argc == 8);
    CHECK(!chdir(argv[1]));
    struct utsname u;
    CHECK(!uname(&u));
    printf("system %s %s %s\n", u.sysname, u.release, u.machine);
#ifdef __linux__
    // The first process of the initramfs can still be waiting for the
    // kernel random source. Keep that cost visible in both trial orders.
    unsigned char b;
    int ready = getrandom(&b, 1, GRND_NONBLOCK) == 1;
    CHECK(ready || errno == EAGAIN);
    int wait = atoi(argv[7]);
    uint64_t start = nanos();
    if (wait) CHECK(getrandom(&b, 1, 0) == 1);
    printf("random %d %d %" PRIu64 "\n", ready, wait, wait ? nanos() - start : 0);
#endif
    uint64_t t = nanos();
    void *backend = load(argv[2]);
    __typeof__(&ct30_version) version = symbol(backend, "ct30_version");
    const char *info = version();
    CHECK(info && *info);
    printf("backend %" PRIu64 " %s\n", nanos() - t, info);
    void *handles[IMPLEMENTATIONS];
    int reverse = atoi(argv[6]);
    CHECK(reverse == 0 || reverse == 1);
    for (int i = 0; i < 2; ++i) {
        int j = i ^ reverse;
        handles[j] = compile(backend, j, argv[3 + j]);
    }
    t = nanos();
    handles[DIRECT] = load(argv[5]);
    printf("direct %" PRIu64 "\n", nanos() - t);
    CHECK(handles[0] != handles[1] && handles[0] != handles[2] && handles[1] != handles[2]);
    FILE *samples = fopen("./samples.tmp", "w+b");
    CHECK(samples);
    const Case *tests = verify(handles, samples);
    const int order[6][3] = {{0,1,2},{2,1,0},{1,2,0},{0,2,1},{2,0,1},{1,0,2}};
    for (const Case *test = tests; test->name; ++test) {
        for (int j = 0; j < IMPLEMENTATIONS; ++j) batch(test, j);
        for (int round = 0; round < 12; ++round) {
            for (int k = 0; k < IMPLEMENTATIONS; ++k) {
                int j = order[round % 6][k];
                t = nanos();
                batch(test, j);
                uint64_t dt = nanos() - t;
                printf("batch %s %d %d %d %" PRIu64 "\n", test->name, test->calls, round, j, dt);
            }
        }
    }
    for (int j = 0; j < IMPLEMENTATIONS; ++j) CHECK(!dlclose(handles[j]));
    // LLVM owns process-global exit callbacks. Keep its handle until exit.
    CHECK(!fseek(samples, 0, SEEK_SET));
    puts("samples");
    unsigned char buf[8192];
    size_t n;
    while ((n = fread(buf, 1, sizeof buf, samples)) != 0) CHECK(fwrite(buf, 1, n, stdout) == n);
    CHECK(feof(samples) && !fclose(samples));
    return 0;
}
