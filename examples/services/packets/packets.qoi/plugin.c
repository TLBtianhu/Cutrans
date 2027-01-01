// QOI stream to ct.image. Keep only the running pixel, the color index and
// the requested output. No decoded source raster is allocated.
#include "media/Region.h"

typedef struct { uint8_t r, g, b, a; } Pixel;
typedef struct {
    const uint8_t *p, *end;
    Pixel pixel, index[64];
    size_t count;
} Decoder;

static uint32_t big32(const uint8_t *p) {
    return (uint32_t)p[0] << 24 | (uint32_t)p[1] << 16 | (uint32_t)p[2] << 8 | p[3];
}

// Decode whole packets, including repeated pixels. count is the first
// position outside the current run, so repeated requests cost nothing.
static int through(Decoder *d, size_t position) {
    while (d->count <= position) {
        if (d->p >= d->end) return 0;
        uint8_t op = *d->p++;
        Pixel v = d->pixel;
        if (op >= 254) {                          // RGB, RGBA
            if (d->end - d->p < (op == 254 ? 3 : 4)) return 0;
            v.r = *d->p++;
            v.g = *d->p++;
            v.b = *d->p++;
            if (op == 255) v.a = *d->p++;
        } else if (op < 64) {                    // INDEX
            v = d->index[op];
        } else if (op < 128) {                   // DIFF
            v.r += ((op >> 4) & 3) - 2;
            v.g += ((op >> 2) & 3) - 2;
            v.b += (op & 3) - 2;
        } else if (op < 192) {                   // LUMA
            if (d->p >= d->end) return 0;
            uint8_t second = *d->p++;
            int dg = (op & 63) - 32;
            v.r += dg + (second >> 4) - 8;
            v.g += dg;
            v.b += dg + (second & 15) - 8;
        } else {                                 // RUN
            d->count += op & 63;
        }
        d->index[(v.r * 3 + v.g * 5 + v.b * 7 + v.a * 11) % 64] = v;
        d->pixel = v;
        ++d->count;
    }
    return 1;
}

static size_t sample(size_t at, size_t src, size_t dst) {
    return (2 * at + 1) * src / (2 * dst);
}

CTV ct_render(CT *c, CTV values) {
    CTV asset = c->asset(c, (uint64_t)c->number(c->get(values, "source")));
    if (!asset) return NULL;
    size_t n = 0;
    const uint8_t *src = c->data(asset, &n);
    if (!src || n < 23 || memcmp(src, "qoif", 4) ||
        (src[12] != 3 && src[12] != 4) || src[13] > 1 ||
        memcmp(src + n - 8, "\0\0\0\0\0\0\0\1", 8))
        return c->fail(c, "QOI 文件头或结束标记无效");
    size_t sw = big32(src + 4), sh = big32(src + 8);
    if (!sw || !sh || sw > 400000000 / sh)
        return c->fail(c, "QOI 画幅无效或超过四亿像素");

    CTRegion area;
    if (!ct_region(c, c->request, &area))
        return c->fail(c, "QOI 画布采样区域无效");
    size_t w = c->number(c->get(c->request, "width"));
    size_t h = c->number(c->get(c->request, "height"));
    size_t row = (size_t)area.width * sizeof(Pixel);
    void *storage = NULL;
    CTV image = c->buffer(c, row * area.height, &storage);
    if (!image || !storage) return NULL;

    Decoder d = {.p = src + 14, .end = src + n - 8, .pixel = {0, 0, 0, 255}};
    size_t previous = SIZE_MAX;
    for (int y = 0; y < area.height; y++) {
        size_t sy = sample(area.y + y, sh, h);
        Pixel *dst = (Pixel *)storage + (size_t)y * area.width;
        if (sy == previous) {
            memcpy(dst, dst - area.width, row);
            continue;
        }
        for (int x = 0; x < area.width; x++) {
            size_t sx = sample(area.x + x, sw, w);
            if (!through(&d, sy * sw + sx))
                return c->fail(c, "QOI 像素数据截断");
            dst[x] = d.pixel;
        }
        previous = sy;
    }
    // Even when the user only needs the top-left pixel, reject a bad tail.
    if (!through(&d, sw * sh - 1) || d.count != sw * sh || d.p != d.end)
        return c->fail(c, "QOI 像素数与画幅不一致");
    return image;
}
