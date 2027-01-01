/* Enabled by the test harness in a disposable copy of the package. */
#include <stdio.h>
#include <time.h>
static unsigned long long field_ns(clockid_t clock) {
    struct timespec ts;
    clock_gettime(clock,&ts);
    return (unsigned long long)ts.tv_sec*1000000000ULL + ts.tv_nsec;
}
static bool trace_paint(Flow p, uint8_t *out, size_t stride, FlowStop stop, void *ctx) {
    fprintf(stderr,"FIELD begin %u %u %u %.10g %llu %p\n",
            p.width,p.height,p.length,p.phase,field_ns(CLOCK_REALTIME),(void *)pthread_self());
    unsigned long long start = field_ns(CLOCK_MONOTONIC);
    bool ok = flow_paint(p,out,stride,stop,ctx);
    unsigned long long duration = field_ns(CLOCK_MONOTONIC)-start;
    fprintf(stderr,"FIELD end %u %u %u %.10g %llu %p %llu %d\n",
            p.width,p.height,p.length,p.phase,field_ns(CLOCK_REALTIME),(void *)pthread_self(),duration,ok);
    return ok;
}
#define flow_paint trace_paint
