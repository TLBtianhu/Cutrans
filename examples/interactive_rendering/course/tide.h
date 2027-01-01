#ifndef TIDE_H
#define TIDE_H
#include <stdint.h>

enum { TW = 240, TH = 144, N = 1024 };
typedef struct {
    uint32_t tick, rng;
    struct { int32_t x,y,u,v; } mote[N];
    uint8_t wake[TH][TW];
} Tide;

void tide_seed(Tide *s, unsigned seed);
void tide_step(Tide *s, unsigned spin);
void tide_rgba(const Tide *s, uint8_t *dst, unsigned stride);
#endif
