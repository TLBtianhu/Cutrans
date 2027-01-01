#include "field.h"
#include <stdlib.h>
#include <stdio.h>
#include <time.h>
int main(int argc, char **argv) {
    if (argc!=4) {
        fprintf(stderr,"Usage: field K frames output.rgba\n");
        return 2;
    }
    int k=atoi(argv[1]), n=atoi(argv[2]);
    if (n<1 || n>10000 || k<0 || k>500) return 2;
    uint8_t pixels[W*H*4];
    clock_t start=clock();
    for (int i=0;i<n;i++) julia(pixels,k);
    fprintf(stderr,"%.6f\n",1e3*(clock()-start)/(n*CLOCKS_PER_SEC));
    FILE *out=fopen(argv[3],"wb");
    return !out || fwrite(pixels,1,sizeof pixels,out)!=sizeof pixels || fclose(out);
}
