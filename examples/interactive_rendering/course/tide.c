#include "tide.h"
#include <string.h>

static unsigned sample(Tide *s) {
    s->rng = s->rng * 1664525u + 1013904223u;
    return s->rng >> 8;
}

static void spawn(Tide *s, int i) {
    s->mote[i].x = (int)(sample(s) % (TW * 256));
    s->mote[i].y = (int)(sample(s) % (TH * 256));
    s->mote[i].u = 0;
    s->mote[i].v = 0;
}

void tide_seed(Tide *s, unsigned seed) {
    memset(s, 0, sizeof(*s));
    s->rng = seed;
    for (int i=0; i<N; ++i) spawn(s,i);
}

static uint8_t sat(int x) { return x < 0 ? 0 : x > 255 ? 255 : x; }

// Counter-rotating eddies carry plankton. Particle coordinates use 1/256 pixel.
void tide_step(Tide *s, unsigned spin) {
    for (int y=0; y<TH; ++y)
        for (int x=0; x<TW; ++x)
            s->wake[y][x] = (s->wake[y][x] * 237) / 256;
    int shift = (int)(s->tick % 160);
    shift = (shift < 80 ? shift : 160-shift) / 2 - 20;
    for (int i=0; i<N; ++i) {
        int x = s->mote[i].x/256, y = s->mote[i].y/256;
        int u = 104, v = 0;
        for (int j=-1; j<=1; j+=2) {
            int dx=x-TW/2-j*43, dy=y-TH/2-j*shift;
            int strength = j * (int)spin * 160;
            int r2 = 420 + dx*dx + dy*dy;
            u -= dy*strength/r2;
            v += dx*strength/r2;
        }
        s->mote[i].u += (u-s->mote[i].u)/3;
        s->mote[i].v += (v-s->mote[i].v)/3;
        s->mote[i].x = (s->mote[i].x + s->mote[i].u + TW*256) % (TW*256);
        s->mote[i].y = (s->mote[i].y + s->mote[i].v + TH*256) % (TH*256);
        s->wake[y][x] = sat(s->wake[y][x]+164);
        if (sample(s)%181 == 0) spawn(s,i);
    }
    s->tick++;
}

void tide_rgba(const Tide *s, uint8_t *dst, unsigned stride) {
    for (int y=0; y<TH; ++y) {
        uint8_t *p=dst+y*stride;
        for (int x=0; x<TW; ++x) {
            int k=s->wake[y][x];
            *p++=sat(7+k*k/280);
            *p++=sat(17+k*5/4);
            *p++=sat(39+k);
            *p++=255;
        }
    }
}
