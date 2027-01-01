#include "Cutrans.h"
#include <pthread.h>
#include <stdlib.h>
#ifdef __clang__
#pragma clang fp contract(off)
#endif
#include "flow.c"
#ifdef FIELD_TRACE
#include "probe.h"
#endif

typedef struct {
    Flow p;
    uint8_t *out;
    CTCompletion done;
    pthread_t thread;
    bool started;
} Frame;

static bool cancelled(void *data, unsigned rows) {
    (void)rows;
    Frame *f = data;
    if (!f->done.cancelled(f->done.token)) return false;
#ifdef FIELD_TRACE
    fprintf(stderr,"FIELD cancel %u %u %u %.10g %llu %p %u\n",f->p.width,f->p.height,
            f->p.length,f->p.phase,field_ns(CLOCK_REALTIME),(void *)pthread_self(),rows);
#endif
    return true;
}

static void *paint(void *data) {
    Frame *f = data;
    bool ok = flow_paint(f->p, f->out, f->p.width*4u, cancelled, f);
    f->done.finish(f->done.token, ok ? NULL : "涡流绘制已取消");
    return NULL;
}

static void start(void *data, CTCompletion done) {
    Frame *f = data;
    f->done = done;
    f->started = true;
    if (pthread_create(&f->thread,NULL,paint,f) != 0) {
        f->started = false;
        done.finish(done.token, "无法启动涡流绘制线程");
    }
}

static void join_frame(void *data) {
    Frame *f = data;
    if (f->started) pthread_join(f->thread,NULL);
    free(f);
}

CTV ct_render(CT *c, CTV values) {
    double width = c->number(c->get(c->request,"width"));
    double height = c->number(c->get(c->request,"height"));
    double t = c->number(c->get(c->request,"t"));
    if (width < 1 || width > 8192 || height < 1 || height > 8192)
        return c->fail(c,"涡流画幅的宽高须在 1 至 8192 像素之间");
    Flow p = {
        .width = (unsigned)width, .height = (unsigned)height,
        .length = (unsigned)c->number(c->get(values,"length")),
        .seed = (uint32_t)c->number(c->get(values,"seed")),
        .phase = (float)(c->number(c->get(values,"phase")) + fmod(t,8.)/8.),
        .twist = (float)c->number(c->get(values,"twist")),
    };
    if (!flow_valid(p)) return c->fail(c,"涡流参数超出范围");
#ifdef FIELD_TRACE
    fprintf(stderr,"FIELD eval %u %u %u %.10g %llu %p\n",p.width,p.height,p.length,
            p.phase,field_ns(CLOCK_REALTIME),(void *)pthread_self());
#endif
    void *out = NULL;
    CTV result = c->buffer(c,(size_t)p.width*p.height*4u,&out);
    if (!result || !out) return NULL;
#ifdef FIELD_SYNC
    return flow_paint(p,out,p.width*4u,NULL,NULL) ? result : c->fail(c,"绘制失败");
#endif
    Frame *f = calloc(1,sizeof *f);
    if (!f) return c->fail(c,"无法分配涡流绘制任务");
    f->p = p;
    f->out = out;
    CTV pending = c->pending(c,result,f,start,join_frame);
    if (!pending) free(f);
    return pending;
}
