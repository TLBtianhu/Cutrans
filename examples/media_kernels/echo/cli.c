#include "sonar.h"
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

static float buffer[SAMPLES];
int main(int argc, char **argv) {
    if (argc!=8) {
        fprintf(stderr,"Usage: sonar d1 d2 d3 d4 sound_speed reflectivity mono.f32\n");
        return 2;
    }
    double in[6];
    for (int i=0; i<6; ++i) {
        char *end;
        in[i]=strtod(argv[i+1],&end);
        if (*end || end==argv[i+1]) return 2;
    }
    Tank t={{in[0],in[1],in[2],in[3]},in[4],in[5]};
    if (!valid(&t)) return 2;
    trace(&t,0,SAMPLES,buffer);
    FILE *f=fopen(argv[7],"wb");
    if (!f || fwrite(buffer,sizeof(float),SAMPLES,f)!=SAMPLES || fclose(f)) return 1;
    printf("{\"rate\":%d,\"frames\":%d,\"readings\":[",RATE,SAMPLES);
    for (int i=0; i<SHOTS; ++i) {
        Reading r=measure(buffer+PERIOD*i,t.speed);
        printf("%s{\"offset\":%d,\"metres\":%.9f,\"correlation\":%.9f}",
               i?",":"",r.offset,r.metres,r.correlation);
    }
    const int n=100;
    clock_t start=clock();
    for (int i=0; i<n; ++i) trace(&t,0,SAMPLES,buffer);
    printf("],\"trace_us\":%.3f}\n",1e6*(clock()-start)/(CLOCKS_PER_SEC*n));
    return 0;
}
