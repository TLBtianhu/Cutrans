#define _POSIX_C_SOURCE 200809L
#include "luma.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

static double seconds(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t)) abort();
    return (double)t.tv_sec + (double)t.tv_nsec * 1e-9;
}

static int clip(int n) { return n < 0 ? 0 : n > 255 ? 255 : n; }

/* Deterministic detail, noise, sharp and gradual transitions, translucent bands.
   The pattern is expressed in pixels so larger images retain high frequencies. */
static void chart(uint8_t *p, int w, int h) {
    uint32_t state = 24301;
    for (int y = 0; y < h; y++) {
        for (int x = 0; x < w; x++, p += 4) {
            state = state * 1664525u + 1013904223u;
            int grain = (int)(state >> 28) - 8;
            int swatch = (x / 64 + y / 64) % 3;
            int base = 40 + (x % 320) / 3 + 48 * swatch;
            int fine = (x / 4 + y / 5) % 2 ? 10 : -10;
            int v = base + grain + ((y / 32) % 2 ? fine : 0);
            p[0] = clip(v - 18 + swatch * 10);
            p[1] = clip(v + 4);
            p[2] = clip(v + 22 - swatch * 10);
            p[3] = y % 180 >= 160 ? (uint8_t)x : 255;
        }
    }
}

int main(int argc, char **argv) {
    if (argc != 4) return 2;
    int w = atoi(argv[1]), h = atoi(argv[2]), n = atoi(argv[3]);
    if (w < 1 || w > 16384 || h < 1 || h > 16384 || n < 1 || n > 1000) return 2;
    size_t stride = 4u * w, bytes = stride * h;
    uint8_t *src = malloc(bytes), *dst = malloc(bytes);
    LumaColumn *tmp = malloc(sizeof(*tmp) * w);
    double *ms = malloc(sizeof(double) * (n+1));
    if (!src || !dst || !tmp || !ms) return 1;
    chart(src, w, h);
    LumaSettings s = LUMA_DEFAULTS;
    for (int i = 0; i <= n; i++) {
        double t = seconds();
        if (luma_apply(src, stride, dst, stride, w, h, s, tmp, w)) return 1;
        ms[i] = (seconds() - t) * 1000;
    }
    for (int i = 0; i <= n; i++) printf("%.6f\n", ms[i]);
    FILE *f = fopen("chart.pam", "wb");
    if (!f || fprintf(f, "P7\nWIDTH %d\nHEIGHT %d\nDEPTH 4\nMAXVAL 255\n"
                      "TUPLTYPE RGB_ALPHA\nENDHDR\n", w, h) < 0 ||
        fwrite(src, 1, bytes, f) != bytes || fclose(f)) return 1;
    f = fopen("kernel.rgba", "wb");
    if (!f || fwrite(dst, 1, bytes, f) != bytes || fclose(f)) return 1;
    free(ms); free(tmp); free(dst); free(src);
    return 0;
}
