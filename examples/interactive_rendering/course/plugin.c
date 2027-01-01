#include "Cutrans.h"
#include "tide.c"
#ifdef TIDE_TRACE
#include <stdio.h>
#include <time.h>
#endif

static int valid(const Tide *s, uint64_t tick) {
    if (s->tick != tick) return 0;
    for (int i=0; i<N; i++) {
        if ((unsigned)s->mote[i].x >= TW*256 || (unsigned)s->mote[i].y >= TH*256 ||
            s->mote[i].u < -2000 || s->mote[i].u > 2000 ||
            s->mote[i].v < -2000 || s->mote[i].v > 2000) return 0;
    }
    return 1;
}

CTV ct_render(CT *c, CTV values) {
    unsigned seed = c->number(c->get(values,"seed"));
    unsigned spin = c->number(c->get(values,"spin"));
    double t = c->number(c->get(c->request,"t"));
    unsigned n = t <= 0 ? 0 : t >= 2000 ? 60000 : (unsigned)(t*30+1e-9);
    unsigned w = c->number(c->get(c->request,"width"));
    unsigned h = c->number(c->get(c->request,"height"));
    void *pixels;
    CTV out = c->buffer(c,(size_t)w*h*4,&pixels);
    if (!out) return NULL;
    const char *key = "tide/v1/240x144/30hz";
    Tide state;
    uint64_t found = 0;
#ifdef TIDE_TRACE
    struct timespec start, end;
    clock_gettime(CLOCK_MONOTONIC,&start);
#endif
    CTV saved = c->restore(c,key,n,&found);
    size_t len=0;
    const void *p=saved ? c->data(saved,&len) : NULL;
    if (p && len == sizeof state) memcpy(&state,p,sizeof state);
    if (!p || len != sizeof state || found>n || !valid(&state,found)) {
        tide_seed(&state,seed);
        found=0;
    }
    while (state.tick < n) tide_step(&state,spin);
    if (n>found && (n%30==0 || n-found>=30)) {
        void *storage;
        CTV record=c->buffer(c,sizeof state,&storage);
        if (record) {
            memcpy(storage,&state,sizeof state);
            c->checkpoint(c,key,n,record);
        }
    }
    uint8_t rgba[TH][TW][4];
    tide_rgba(&state,&rgba[0][0][0],TW*4);
#ifdef TIDE_TRACE
    clock_gettime(CLOCK_MONOTONIC,&end);
    fprintf(stderr,"TIDE %u %u %u %llu %u %u %zu %.3f\n",seed,spin,n,
            (unsigned long long)found,w,h,sizeof state,
            (end.tv_sec-start.tv_sec)*1000.0+(end.tv_nsec-start.tv_nsec)/1e6);
#endif
    for (unsigned y=0; y<h; ++y)
        for (unsigned x=0; x<w; ++x)
            memcpy((uint8_t*)pixels+((size_t)y*w+x)*4,rgba[y*TH/h][x*TW/w],4);
    return out;
}
