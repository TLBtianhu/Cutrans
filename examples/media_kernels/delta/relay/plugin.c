#include "Cutrans.h"
#include <stdio.h>
#include <time.h>

CTV ct_render(CT *c, CTV values) {
    uint64_t id = c->number(c->get(values,"source"));
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC,&ts);
    fprintf(stderr,"DELTA relay %.6f %d %.9f\n",ts.tv_sec+1e-9*ts.tv_nsec,(int)id,
            c->number(c->get(c->request,"t")));
    return c->read(c,id,NULL);
}
