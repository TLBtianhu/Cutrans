// Test-only wrapper for wall time from ct_render entry to return.
#include <stdio.h>
#include <time.h>

#define ct_render measured_render
#include "adapter.c"
#undef ct_render

static long long ns(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec * 1000000000LL + t.tv_nsec;
}

CTV ct_render(CT *c, CTV values) {
    long long start = ns();
    CTV image = measured_render(c, values);
    long long elapsed = ns() - start;
    fprintf(stderr, "orbit_draw_ns=%lld\n", elapsed);
    return image;
}
