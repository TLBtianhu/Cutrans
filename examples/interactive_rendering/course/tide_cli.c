#define _POSIX_C_SOURCE 200809L
#include "tide.h"
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

static double seconds(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec + t.tv_nsec*1e-9;
}
int main(int argc, char **argv) {
    if (argc != 4) {
        fprintf(stderr, "usage: tide seed spin[1..200] steps > image.rgba\n");
        return 2;
    }
    unsigned seed=atoi(argv[1]), spin=atoi(argv[2]), steps=atoi(argv[3]);
    if (spin<1 || spin>200 || steps>60000) return 2;
    Tide s;
    uint8_t buf[TH*TW*4];
    double t=seconds();
    tide_seed(&s,seed);
    for (unsigned i=0; i<steps; ++i) tide_step(&s,spin);
    tide_rgba(&s,buf,TW*4);
    fprintf(stderr,"%.3f\n",(seconds()-t)*1000);
    return fwrite(buf,1,sizeof(buf),stdout)==sizeof(buf) ? 0 : 1;
}
