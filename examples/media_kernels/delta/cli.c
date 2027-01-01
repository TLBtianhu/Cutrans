#include <stdio.h>
#include <stdlib.h>
#include <math.h>
#include <time.h>
#include "estuary.h"

static double now(void){
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec + ts.tv_nsec / 1.e9;
}
static int count(const char *s){
    char *end;
    long n = strtol(s,&end,10);
    return *end || n < 1 || n > 16384 ? 0 : (int)n;
}
int main(int argc, char** argv) {
    if (argc!=5) {
        fprintf(stderr,"estuary width height tide-radians repetitions > chart.rgba\n");
        return 2;
    }
    int w=count(argv[1]), h=count(argv[2]), reps=count(argv[4]);
    char *end;
    double t=strtod(argv[3],&end);
    if(!w || !h || !reps || *end || end==argv[3] || !isfinite(t)) return 2;
    uint8_t *frame=malloc((size_t)w*h*4);
    if(!frame) return 1;
    for(int i=0;i<reps;++i) {
        double start=now();
        for(int y=0;y<h;++y) chart_row(frame + y*w*4,w,h,y,t);
        fprintf(stderr,"%.6f\n",(now()-start)*1000);
    }
    int ok=fwrite(frame,4,(size_t)w*h,stdout)==(size_t)w*h && !fflush(stdout);
    free(frame);
    return ok ? 0 : 1;
}
