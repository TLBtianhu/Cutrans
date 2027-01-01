#define _POSIX_C_SOURCE 200809L
#include "../quietspan.c"
#include <stdint.h>
#include <time.h>

static uint64_t nano(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint64_t)t.tv_sec*1000000000 + t.tv_nsec;
}

uint64_t measure(const float *input, float *output) {
    QuietSpan *s = qs_create(48000, 2, qs_defaults());
    if (!s) return 0;
    uint64_t start = nano();
    qs_process(s, input, output, 192000);
    uint64_t duration = nano() - start;
    qs_destroy(s);
    return duration;
}

#ifdef COLD_RUN
#include <stdio.h>
static float input[384000], output[384000];
int main(void) {
    if (fread(input, sizeof(float), 384000, stdin) != 384000) return 1;
    memset(output, 0, sizeof output);
    uint64_t elapsed = measure(input, output);
    fprintf(stderr, "%llu\n", (unsigned long long)elapsed);
    return fwrite(output, sizeof(float), 384000, stdout) != 384000;
}
#endif
