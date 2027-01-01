// Straight RGBA to PNG. A single IDAT contains zlib stored blocks.
// No color conversion, mutable globals or platform-specific libraries.
#include "Cutrans.h"
#include <limits.h>

static void big32(uint8_t *p, uint32_t n) {
    p[0] = n >> 24;
    p[1] = n >> 16;
    p[2] = n >> 8;
    p[3] = n;
}

static uint8_t *finish_chunk(uint8_t *start, uint8_t *end, const uint32_t *table) {
    big32(start, (uint32_t)(end - start - 8));
    uint32_t crc = UINT32_MAX;
    for (uint8_t *p = start + 4; p != end; ++p)
        crc = table[(crc ^ *p) & 255] ^ (crc >> 8);
    big32(end, ~crc);
    return end + 4;
}

static size_t dimension(CT *c, CTV input, const char *key) {
    CTV field = c->get(input, key);
    if (c->kind(field) != CT_NUMBER) return 0;
    double d = c->number(field);
    return d >= 1 && d <= INT32_MAX && (int32_t)d == d ? (size_t)d : 0;
}

CTV ct_service(CT *c, CTV input) {
    size_t w = dimension(c, input, "width"), h = dimension(c, input, "height");
    size_t length = 0;
    const uint8_t *rgba = c->data(c->get(input, "rgba"), &length);
    if (!w || !h || w > (INT32_MAX / h - 1) / 4)
        return c->fail(c, "PNG 画幅为空或超过单个 IDAT 块上限");
    if (!rgba || length != w * h * 4)
        return c->fail(c, "PNG 输入必须为整幅 RGBA8");

    const size_t stride = 1 + w * 4; // one filter byte per row
    const size_t size = stride * h;
    const size_t idat_size = 6 + size + 5 * ((size + 65534) / 65535);
    if (idat_size > INT32_MAX) return c->fail(c, "PNG 超出单个 IDAT 块上限");
    void *storage = NULL;
    CTV file = c->buffer(c, 8 + 25 + 12 + idat_size + 12, &storage);
    if (!file || !storage) return NULL;

    uint32_t table[256];
    for (unsigned i = 0; i < 256; i++) {
        uint32_t crc = i;
        for (int k = 0; k < 8; k++)
            crc = (crc >> 1) ^ ((crc & 1) ? 0xedb88320u : 0);
        table[i] = crc;
    }
    uint8_t *p = storage;
    memcpy(p, "\x89PNG\r\n\032\n", 8);
    p += 8;
    memcpy(p + 4, "IHDR", 4);
    big32(p + 8, (uint32_t)w);
    big32(p + 12, (uint32_t)h);
    memcpy(p + 16, "\x08\x06\0\0\0", 5);
    p = finish_chunk(p, p + 21, table);

    uint8_t *chunk = p;
    memcpy(p + 4, "IDAT\x78\x01", 6);
    p += 10;

    uint32_t a = 1, b = 0; // Adler-32 over scanlines, excluding block headers
    for (size_t left = size; left; ) {
        size_t count = left > 65535 ? 65535 : left;
        *p++ = left == count;
        *p++ = count;
        *p++ = count >> 8;
        *p++ = ~count;
        *p++ = (~count) >> 8;
        uint8_t *begin = p;
        size_t limit = left - count;
        while (left > limit) {
            const size_t column = (size - left) % stride;
            if (!column) {
                *p++ = 0;
                --left;
            } else {
                size_t n = stride - column;
                if (n > left - limit) n = left - limit;
                memcpy(p, rgba, n);
                rgba += n;
                p += n;
                left -= n;
            }
        }
        while (begin < p) {
            // Reduce often enough to keep the running sums in 32 bits.
            size_t n = p - begin > 4096 ? 4096 : (size_t)(p - begin);
            for (size_t k = 0; k < n; ++k) {
                a += *begin++;
                b += a;
            }
            a %= 65521;
            b %= 65521;
        }
    }
    big32(p, (b << 16) | a);
    p = finish_chunk(chunk, p + 4, table);
    memcpy(p + 4, "IEND", 4);
    finish_chunk(p, p + 8, table);
    return file;
}
