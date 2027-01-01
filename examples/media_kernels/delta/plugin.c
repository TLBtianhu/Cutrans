#include "Cutrans.h"
#include "estuary.c"
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

typedef struct {
    CTCompletion done;
    pthread_t thread;
    int w,h,delay_ms,threaded;
    double content_time, tide, submitted;
    uint8_t *pixels;
} Work;

static double now(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC,&ts);
    return ts.tv_sec + 1.e-9*ts.tv_nsec;
}
static void trace(Work *w,const char *event) {
    fprintf(stderr,"DELTA %s %.6f %.9f %d %d %.9f %.9f\n",
            event, now(), w->submitted,w->w,w->h,w->content_time,w->tide);
}
static void *run(void *context){
    Work *w=context;
    CTCompletion done=w->done;
    double until=w->submitted + w->delay_ms/1000.;
    struct timespec tick={.tv_nsec=2000000};
    while(now()<until){
        if (done.cancelled(done.token)) goto cancel;
        nanosleep(&tick,NULL);
    }
    trace(w,"compute");
    for(int y=0;y<w->h;++y){
        if (done.cancelled(done.token)) goto cancel;
        chart_row(w->pixels + (size_t)y*w->w*4,w->w,w->h,y,w->content_time+w->tide);
    }
    trace(w,"success");
    done.finish(done.token,NULL);
    return NULL;
cancel:
    trace(w,"cancelled");
    done.finish(done.token,"cancelled");
    return NULL;
}
static void start(void *context,CTCompletion done) {
    Work *w=context;
    w->done=done;
    w->submitted=now();
    w->threaded=1;
    trace(w,"start");
    if(pthread_create(&w->thread,NULL,run,w)){
        w->threaded=0;
        trace(w,"failed");
        done.finish(done.token,"pthread_create");
    }
}
static void join(void *context){
    Work *w=context;
    if (w->threaded) pthread_join(w->thread,NULL);
    trace(w,"joined");
    free(w);
}
CTV ct_render(CT *c,CTV values) {
    int width=c->number(c->get(c->request,"width"));
    int height=c->number(c->get(c->request,"height"));
    if(width<1 || height<1 || width>16384 || height>16384) return c->fail(c,"画幅超限");
    void *pixels=NULL;
    CTV image=c->buffer(c,(size_t)width*height*4,&pixels);
    if(!image || !pixels) return NULL;
    Work *w=calloc(1,sizeof *w);
    if(!w) return c->fail(c,"分配失败");
    w->pixels=pixels;
    w->w=width;
    w->h=height;
    w->content_time=c->number(c->get(c->request,"t"));
    w->tide=c->number(c->get(values,"tide"));
    /* Optional test latency only. Never changes content or blocks start. */
    const char *ms=getenv("DELTA_DELAY_MS");
    if(ms) w->delay_ms=(int)fmax(0.,fmin(4000.,strtod(ms,NULL)));
    CTV r=c->pending(c,image,w,start,join);
    if(!r) free(w);
    return r;
}
