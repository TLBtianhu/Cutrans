#include "luma.h"
#include <limits.h>
#include <string.h>

int luma_valid(LumaSettings p) {
    return p.radius >= 1 && p.radius <= 127 && p.strength >= -100 &&
           p.strength <= 300 && p.noise >= 0 && p.noise <= 64 &&
           p.edge >= 1 && p.edge <= 255;
}

static inline unsigned luma(const uint8_t *p) {
    /* Rec.709 luma coefficients scaled to sum to 65536. */
    return (13933u * p[0] + 46871u * p[1] + 4732u * p[2] + 32768u) >> 16;
}

/* The largest column sum is 255 pixels times 255^3, which fits uint32_t.
   Remove the outgoing row before adding its replacement. */
static inline void accumulate(LumaColumn *columns, const uint8_t *row, int w, int add) {
    for (int x = 0; x < w; x++, row += 4) {
        unsigned a = row[3], y = luma(row);
        unsigned da = add ? a : 0u - a;
        columns[x].a += da;
        columns[x].y += da * y;
        columns[x].yy += da * y * y;
    }
}

static inline int shift(uint64_t a, uint64_t y, uint64_t yy, int center, LumaSettings p) {
    /* Mean and detail in units of 1/256 code. */
    int mean = (int)((y * 256 + a / 2) / a);
    int d = center * 256 - mean;
    /* Exact weighted variance rounded once. At radius 127,
       sum(a*y^2)*sum(a) <= (255^3)^2*255^2 < 2^64. */
    uint64_t aa = a * a;
    int v = (int)((yy * a - y * y + aa / 2) / aa);
    int n = p.noise * p.noise;
    int e = p.edge * p.edge;
    int residual = (int)(((int64_t)d * d + 32768) / 65536);
    /* A local signal-to-noise estimate gates detail. For denoising, use the
       complementary noise fraction. The second factor protects strong edges
       and isolated outliers in both modes. Round symmetrically. */
    int selected = p.strength < 0 ? n : v;
    if (!selected || !d) return 0;
    int64_t num = (int64_t)p.strength * d * selected * e;
    int64_t den = (int64_t)25600 * (v + n) * (e + v + residual);
    return (int)((num + (num < 0 ? -den / 2 : den / 2)) / den);
}

static inline int min2(int a, int b) { return a < b ? a : b; }
static inline int max2(int a, int b) { return a > b ? a : b; }

int luma_apply(const uint8_t *src, size_t ss, uint8_t *dst, size_t ds,
               int w, int h, LumaSettings p, LumaColumn *columns, size_t count) {
    if (!src || !dst || w <= 0 || h <= 0 || w > INT_MAX - 128 ||
        h > INT_MAX - 128 || !luma_valid(p) || (size_t)w > SIZE_MAX / sizeof(*columns) ||
        ss < (size_t)w * 4 || ds < (size_t)w * 4 ||
        ss > SIZE_MAX / (size_t)h || ds > SIZE_MAX / (size_t)h) return -1;
    if (!p.strength || (p.strength < 0 && p.noise == 0)) {
        for (int y = 0; y < h; y++)
            memcpy(dst + ds * y, src + ss * y, (size_t)w * 4);
        return 0;
    }
    if (!columns || count < (size_t)w) return -1;
    memset(columns, 0, (size_t)w * sizeof(*columns));
    int r = p.radius;
    for (int y = 0; y < min2(r, h); y++) accumulate(columns, src + ss * y, w, 1);
    for (int y = 0; y < h; y++) {
        if (y > r) accumulate(columns, src + ss * (y - r - 1), w, 0);
        if (y + r < h) accumulate(columns, src + ss * (y + r), w, 1);
        uint64_t a = 0, s = 0, sq = 0;
        for (int i = 0; i < min2(r, w); i++) {
            a += columns[i].a;
            s += columns[i].y;
            sq += columns[i].yy;
        }
        const uint8_t *u = src + ss * y;
        uint8_t *v = dst + ds * y;
        for (int x = 0; x < w; x++, u += 4, v += 4) {
            if (x > r) {
                LumaColumn old = columns[x - r - 1];
                a -= old.a; s -= old.y; sq -= old.yy;
            }
            if (x + r < w) {
                LumaColumn next = columns[x + r];
                a += next.a; s += next.y; sq += next.yy;
            }
            int d = u[3] ? shift(a, s, sq, (int)luma(u), p) : 0;
            /* Equal shifts conserve channel differences. Limit all channels
               together to avoid colored fringes at the gamut boundary. */
            int lo = min2(u[0], min2(u[1], u[2]));
            int hi = max2(u[0], max2(u[1], u[2]));
            d = max2(-lo, min2(d, 255 - hi));
            v[0] = u[0] + d; v[1] = u[1] + d; v[2] = u[2] + d; v[3] = u[3];
        }
    }
    return 0;
}
