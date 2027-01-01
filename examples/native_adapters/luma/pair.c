/* A standalone process for paired timings. Read one byte per request and
   publish the last output after timing. Input is headerless RGBA from bench.c. */
#define _POSIX_C_SOURCE 200809L
#include "luma.h"
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

static double now_ms(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t)) abort();
    return t.tv_sec * 1000.0 + t.tv_nsec * 1e-6;
}

int main(int argc, char **argv) {
    if (argc != 3) return 2;
    int w = atoi(argv[1]), h = atoi(argv[2]);
    if (w < 1 || w > 16384 || h < 1 || h > 16384) return 2;
    size_t n = (size_t)w * h * 4;
    uint8_t *src = malloc(n), *dst = malloc(n);
    LumaColumn *tmp = malloc((size_t)w * sizeof(*tmp));
    FILE *in = fopen("in.rgba", "rb");
    if (!src || !dst || !tmp || !in || fread(src, 1, n, in) != n || fclose(in)) return 1;
    LumaSettings settings = LUMA_DEFAULTS;
    int ran = 0;
    while (getchar() != EOF) {
        double begin = now_ms();
        if (luma_apply(src,4u*w,dst,4u*w,w,h,settings,tmp,w)) return 1;
        printf("%.6f\n", now_ms() - begin);
        fflush(stdout);
        ran++;
    }
    FILE *out = fopen("pair.rgba", "wb");
    if (!ran || !out || fwrite(dst, 1, n, out) != n || fclose(out)) return 1;
    free(tmp); free(dst); free(src);
    return 0;
}
