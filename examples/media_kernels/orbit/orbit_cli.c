#include "orbit.h"
#include <stdio.h>
#include <stdlib.h>
#include <math.h>
#include <errno.h>

static double value(const char *arg, double lo, double hi) {
    char *end;
    errno = 0;
    double x = strtod(arg, &end);
    if (end == arg || *end || errno || !isfinite(x) || x < lo || x > hi) {
        fprintf(stderr, "out of range or invalid argument %s\n", arg);
        exit(2);
    }
    return x;
}

int main(int argc, char **argv) {
    if (argc != 5) {
        fprintf(stderr, "usage: orbit WIDTH HEIGHT SECONDS TILT_DEGREES > image.rgba\n");
        return 2;
    }
    double w = value(argv[1], 1, 8192), h = value(argv[2], 1, 8192);
    if (w != floor(w) || h != floor(h)) return 2;
    double t = value(argv[3], -86400, 86400), tilt = value(argv[4], -45, 45);
    size_t bytes = (size_t)w * (size_t)h * 4;
    uint8_t *memory = malloc(bytes);
    if (!memory) return 1;
    orbit_draw(memory, (size_t)w * 4, (int)w, (int)h, t, tilt);
    int ok = fwrite(memory, 1, bytes, stdout) == bytes && fflush(stdout) == 0;
    free(memory);
    return ok ? 0 : 1;
}
