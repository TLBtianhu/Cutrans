#include "Cutrans.h"
#include <time.h>
#include <stdio.h>

static void stamp(const char *phase, unsigned seeds, uint64_t seasons, const char *row) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    dprintf(2, "MOSS %s %u %llu %s %lld\n", phase, seeds,
            (unsigned long long) seasons, row, (long long)t.tv_sec * 1000000000 + t.tv_nsec);
}

// 64 针环织。每季左右相邻针由循环移位给出，按 30 号规则繁殖。
CTV ct_render(CT *c, CTV values) {
    unsigned seeds = c->number(c->get(values, "seeds"));
    uint64_t seasons = c->number(c->get(c->request, "seasons"));
    if (seasons >= 1000000) stamp("start", seeds, seasons,"-");
    uint64_t row = seeds;
    for (uint64_t i=0; i<seasons; ++i) {
        uint64_t left = row << 1 | row >> 63;
        uint64_t right = row >> 1 | row << 63;
        row = left ^ (row | right);
    }
    char pattern[65];
    for (unsigned i=0; i<64; ++i) pattern[i] = row & (1ULL << i) ? 'X' : '.';
    pattern[64] = 0;
    CTV out = c->object(c), stitches = c->str(c,pattern);
    if (!out || !stitches) return NULL;
    c->put(c,out,"stitches",stitches);
    if (seasons >= 1000000) stamp("end", seeds, seasons,pattern);
    return out;
}
