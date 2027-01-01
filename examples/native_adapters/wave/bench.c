#define _POSIX_C_SOURCE 200809L
#include "quietspan.h"
#include <assert.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

enum { RATE = 48000, FRAMES = RATE * 4, VALUES = FRAMES * 2, WARM = 101 };

static double now_ms(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t)) abort();
    return t.tv_sec * 1000.0 + t.tv_nsec / 1000000.0;
}

static void validate(const float *input, float *buffer, const float *expected) {
    QuietSpan *s = qs_create(RATE, 2, qs_defaults());
    assert(s);
    double t[WARM];
    for (int i = 0; i < WARM; ++i) {
        qs_reset(s);
        double start = now_ms();
        qs_process(s, input, buffer, FRAMES);
        t[i] = now_ms() - start;
        assert(!memcmp(buffer, expected, VALUES * sizeof *buffer));
    }
    for (int i = 0; i < WARM; ++i) printf("%.9f\n", t[i]);
    const size_t blocks[] = {1, 127, 480, 1024, 4096, 0};
    for (size_t j = 0; j < sizeof blocks / sizeof *blocks; ++j) {
        qs_reset(s);
        memcpy(buffer, input, VALUES * sizeof *buffer);
        qs_process(s, NULL, NULL, 0);
        for (size_t offset = 0; offset < FRAMES;) {
            size_t n = blocks[j] ? blocks[j] : (offset * 137u) % 1807 + 1;
            if (n > FRAMES - offset) n = FRAMES - offset;
            qs_process(s, buffer + 2*offset, buffer + 2*offset, n);
            offset += n;
        }
        assert(qs_meter(s).frames == FRAMES);
        assert(!memcmp(buffer, expected, VALUES * sizeof *buffer));
    }
    qs_destroy(s);

    QsSettings p = qs_defaults();
    p.highpass_hz = 0;
    p.hold_ms = 0;
    p.attack_ms = 0.1;
    p.release_ms = 1;
    s = qs_create(8000, 1, p);
    assert(s);
    const float levels[] = {-54, -38, -34, -31, -20};
    const double expected_db[] = {24, 8, 1.5, 0, 0};
    for (int j = 0; j < 5; ++j) {
        for (size_t i = 0; i < 1000; ++i) buffer[i] = powf(10, levels[j] / 20);
        qs_process(s, buffer, buffer, 1000);
        assert(fabs(qs_meter(s).reduction_db - expected_db[j]) < 0.0001);
    }
    qs_destroy(s);
    p.ratio = 1;
    p.hold_ms = 500;
    s = qs_create(192000, 2, p);
    assert(s);
    qs_process(s, input, buffer, FRAMES);
    assert(!memcmp(input, buffer, VALUES * sizeof *buffer));
    float edge[] = {NAN, INFINITY, -INFINITY, 1};
    qs_process(s, edge, edge, 2);
    assert(!edge[0] && !edge[1] && !edge[2] && edge[3] == 1);
    qs_destroy(s);
    p.ratio = NAN;
    assert(!qs_create(44100, 1, p));
    assert(!qs_create(44100, 3, qs_defaults()));
}

int main(int argc, char **argv) {
    assert(argc == 3);
    float *in = malloc(VALUES * sizeof(float)), *out = malloc(VALUES * sizeof(float));
    float *scratch = malloc(VALUES * sizeof(float));
    assert(in && out && scratch);
    FILE *f = fopen(argv[1], "rb");
    assert(f && fread(in, sizeof(float), VALUES, f) == VALUES);
    fclose(f);
    double start = now_ms();
    QuietSpan *s = qs_create(RATE, 2, qs_defaults());
    assert(s);
    double ready = now_ms();
    qs_process(s, in, out, FRAMES);
    double end = now_ms();
    printf("%.9f\n%.9f\n", ready-start, end-ready);
    qs_destroy(s);
    f = fopen(argv[2], "wbx");
    assert(f && fwrite(out, sizeof(float), VALUES, f) == VALUES);
    assert(!fclose(f));
    validate(in, scratch, out);
    free(scratch);
    free(out);
    free(in);
    return 0;
}
