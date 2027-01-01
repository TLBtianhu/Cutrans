#include "Cutrans.h"
#include <stdlib.h>
#include <stdatomic.h>
#include <pthread.h>
#include <time.h>
#include <stdio.h>
#include <unistd.h>

#pragma clang fp contract(off)
#include "../field.c"

typedef struct {
    int k, delay, error, launched;
    uintptr_t tag;
    size_t width, height;
    uint8_t *out;
    pthread_t worker;
    CTCompletion ticket;
} Job;

static void trace(Job *j, const char *phase) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    char buf[192];
    int n=snprintf(buf,sizeof buf,"RELAY %lld %llu %d %d %zu %zu %s\n",
        (long long)t.tv_sec*1000000000+t.tv_nsec,(unsigned long long)j->tag,
        j->k,j->delay,j->width,j->height,phase);
    if (n>0 && (size_t)n<sizeof buf) write(2,buf,n);
}

static void paint(Job *j) {
    size_t w=j->width, h=j->height;
    uint8_t grid[4*W*H];
    trace(j,"compute");
    julia(w==W && h==H ? j->out : grid,j->k);
    trace(j,"computed");
    if (w==W && h==H) return;
    for (size_t y=0;y<h;y++) for (size_t x=0;x<w;x++) {
        size_t p=(2*y+1)*H/(2*h)*W+(2*x+1)*W/(2*w);
        memcpy(j->out+4*(y*w+x),grid+4*p,4);
    }
}

static void *work(void *ctx) {
    Job *j=ctx;
    CTCompletion t=j->ticket;
    trace(j,"begin");
    for (int left=j->delay;left>0;left-=5) {
        if (t.cancelled(t.token)) break;
        struct timespec pause={0,1000000L*(left<5?left:5)};
        nanosleep(&pause,NULL);
    }
    const char *err=j->error ? "simulated failure" : NULL;
    if (!err && !t.cancelled(t.token)) paint(j);
    if (t.cancelled(t.token)) err="cancelled";
    trace(j,err ? err[0]=='c' ? "cancel" : "failure" : "success");
    t.finish(t.token,err);
    trace(j,"exit");
    return NULL;
}
static void start(void *ctx,CTCompletion ticket) {
    Job *j=ctx;
    j->ticket=ticket;
    j->launched=pthread_create(&j->worker,NULL,work,j)==0;
    if (!j->launched) ticket.finish(ticket.token,"cannot start thread");
}
static void join_job(void *ctx) {
    Job *j=ctx;
    if (j->launched) pthread_join(j->worker,NULL);
    trace(j,"join");
    Job record={.width=j->width,.height=j->height,.delay=j->delay,.k=j->k,.tag=j->tag};
    free(j);
    trace(&record,"release");
}

CTV ct_render(CT *c,CTV values) {
    size_t w=c->number(c->get(c->request,"width"));
    size_t h=c->number(c->get(c->request,"height"));
    if (!w || !h || w>16384 || h>16384) return c->fail(c,"unsupported dimensions");
    void *out=NULL;
    CTV pixels=c->buffer(c,w*h*4,&out);
    if (!pixels || !out) return NULL;
    const char *mode=c->text(c->get(values,"mode"));
    Job input={.width=w,.height=h,.out=out,.k=c->number(c->get(values,"k"))};
    if (!strcmp(mode,"sync")) {
        paint(&input);
        return pixels;
    }
    input.delay=c->number(c->get(values,"delay"));
    input.error=!strcmp(mode,"error");
    Job *j=malloc(sizeof *j);
    if (!j) return c->fail(c,"out of memory");
    *j=input;
    static atomic_uint serial; /* Trace correlation only. */
    j->tag=1+atomic_fetch_add_explicit(&serial,1,memory_order_relaxed);
    CTV r=c->pending(c,pixels,j,start,join_job);
    if (!r) free(j);
    return r;
}
