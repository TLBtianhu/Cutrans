#include "Cutrans.h"
#include <stdio.h>

typedef uint8_t Card[8][8];

static int read_card(const char *path, Card card) {
    FILE *f = fopen(path, "rb");
    if (!f) return 0;
    // One extra byte catches trailing data without loading a large file.
    char raw[8 * 9 + 1];
    size_t length = fread(raw, 1, sizeof raw, f);
    int valid = length == 72 && feof(f) && !ferror(f);
    fclose(f);
    if (!valid) return 0;
    for (int y = 0; y < 8; ++y) {
        if (raw[y * 9 + 8] != '\n') return 0;
        for (int x = 0; x < 8; ++x) {
            char t = raw[y * 9 + x];
            if (t != '.' && t != '#') return 0;
            card[y][x] = t == '#';
        }
    }
    return 1;
}

static int color(const char *hex, uint8_t rgb[3]) {
    if (!hex || hex[0] != '#' || strlen(hex) != 7) return 0;
    for (int i = 0; i < 6; ++i) {
        char ch = hex[i + 1];
        int n;
        if ('0' <= ch && ch <= '9') n = ch - '0';
        else if ('A' <= ch && ch <= 'F') n = ch - 'A' + 10;
        else if ('a' <= ch && ch <= 'f') n = ch - 'a' + 10;
        else return 0;
        if (i % 2) rgb[i / 2] |= n;
        else rgb[i / 2] = n << 4;
    }
    return 1;
}

CTV ct_validate(CT *c, CTV values) {
    uint8_t temp[3];
    if (!color(c->text(c->get(values, "warp")), temp) ||
        !color(c->text(c->get(values, "weft")), temp))
        return c->str(c, "经纬线请使用 #RRGGBB 格式的不透明颜色");
    return NULL;
}

// Thread centers have coordinate 0. Outer edges approach ±128.
// Both axes use the same pitch to avoid stretching a square weave.
static size_t position(size_t pixel, size_t threads, size_t width) {
    return (pixel * 2 + 1) * (128 * threads) / width;
}

static CTV card_error(CT *c, const char *id, const char *reason) {
    char message[512];
    snprintf(message, sizeof message, "纹板 %s · %s", id, reason);
    return c->fail(c, message);
}

CTV ct_render(CT *c, CTV values) {
    Card card;
    const char *id = c->text(c->get(values, "card"));
    if (!id) return c->fail(c, "缺少纹板字段");
    if (*id) {
        const char *path = c->file(c, id, "");
        if (!path) return card_error(c, id, "无法打开，请检查对应资源包");
        if (!read_card(path, card))
            return card_error(c, id, "须为八行，每行八个 # 或 . 并以 LF 换行");
    } else {
        for (int y = 0; y < 8; ++y)
            for (int x = 0; x < 8; ++x) card[y][x] = !((x + y) & 1);
    }

    uint8_t rgb[2][3];
    if (!color(c->text(c->get(values, "warp")), rgb[1]) ||
        !color(c->text(c->get(values, "weft")), rgb[0]))
        return c->fail(c, "经纬线颜色无效");
    int flip = c->number(c->get(values, "reverse")) != 0;
    size_t threads = (size_t)c->number(c->get(values, "repeat")) * 8;
    size_t width = (size_t)c->number(c->get(c->request, "width"));
    size_t height = (size_t)c->number(c->get(c->request, "height"));
    if (!width || !height || width > SIZE_MAX / 4 / height)
        return c->fail(c, "画幅尺寸超限");

    void *out = NULL;
    CTV image = c->buffer(c, width * height * 4, &out);
    if (!image || !out) return NULL;
    uint8_t *p = out;
    for (size_t y = 0; y < height; ++y) {
        size_t v = position(y, threads, width);
        int j = (v >> 8) & 7, dy = (int)(v & 255) - 128;
        for (size_t x = 0; x < width; ++x) {
            size_t u = position(x, threads, width);
            int i = (u >> 8) & 7, dx = (int)(u & 255) - 128;
            int warp = card[j][i] ^ flip;
            // Shade across each yarn and where it ducks under the next yarn.
            int across = warp ? dx : dy, along = warp ? dy : dx;
            int next = ((warp ? j : i) + (along < 0 ? 7 : 1)) & 7;
            int dives = (warp ? card[next][i] : card[j][next]) != card[j][i];
            int light = 256 - across * across / 128 - dives * along * along / 256;
            for (int k = 0; k < 3; ++k) *p++ = rgb[warp][k] * light / 256;
            *p++ = 255;
        }
    }
    return image;
}
