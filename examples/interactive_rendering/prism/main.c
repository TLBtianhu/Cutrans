#include "prism.h"
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

int main(int argc, char **argv) {
    static Plate photo;
    if (argc!=5) {
        fprintf(stderr,"usage: prism x y iterations output.rgba\n");
        return 2;
    }
    Point top={strtod(argv[1],NULL),strtod(argv[2],NULL)};
    int n=atoi(argv[3]);
    if (!(top.x>=150 && top.x<=330 && top.y>=15 && top.y<=120 && n>0)) return 2;
    clock_t before=clock();
    exposure(photo,top);
    clock_t first=clock();
    for (int i=1;i<n;i++) exposure(photo,top);
    clock_t after=clock();
    printf("{\"first_us\":%.3f,\"steady_us\":%.3f}\n",
           1e6*(first-before)/CLOCKS_PER_SEC,
           n>1?1e6*(after-first)/(n-1)/CLOCKS_PER_SEC:0);
    FILE *out=fopen(argv[4],"wb");
    if (!out || fwrite(photo,1,sizeof(photo),out)!=sizeof(photo) || fclose(out)) return 1;
    return 0;
}
