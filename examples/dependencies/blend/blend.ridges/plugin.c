#include "Cutrans.h"
#include <math.h>
#include <stdio.h>

typedef struct { unsigned char rgb[3]; } Ink;

static int hex_digit(int c) {
    if ('0' <= c && c <= '9') return c - '0';
    if ('a' <= c && c <= 'f') return c - 'a' + 10;
    if ('A' <= c && c <= 'F') return c - 'A' + 10;
    return -1;
}

// The attachment is exactly five #RRGGBB lines, with an optional final LF.
static int read_inks(FILE *f, Ink palette[5]) {
    for (int i = 0; i < 5; ++i) {
        if (fgetc(f) != '#') return 0;
        for (int j = 0; j < 3; ++j) {
            int hi = hex_digit(fgetc(f));
            int lo = hex_digit(fgetc(f));
            if (hi < 0 || lo < 0) return 0;
            palette[i].rgb[j] = (unsigned char)(hi * 16 + lo);
        }
        int end = fgetc(f);
        if (end != '\n' && !(i == 4 && end == EOF)) return 0;
    }
    return fgetc(f) == EOF && !ferror(f);
}

static double clamp(double v) {
    return v < 0 ? 0 : v > 1 ? 1 : v;
}

static double blend(double a, double b, double mix) {
    return a + (b - a) * mix;
}

CTV ct_render(CT *c, CTV values) {
    Ink inks[5] = {{{100,110,121}}, {{229,228,217}}, {{255,254,246}},
                   {{113,123,130}}, {{31,37,45}}};
    const char *chosen = c->text(c->get(values, "ink"));
    if (!chosen) return c->fail(c, "缺少色谱字段");
    if (*chosen) {
        const char *path = c->file(c, chosen, "");
        if (!path) return c->fail(c, "找不到所选色谱");
        FILE *file = fopen(path, "rb");
        if (!file) return c->fail(c, "无法读取色谱附件");
        int ok = read_inks(file, inks);
        fclose(file);
        if (!ok) return c->fail(c, "色谱需要五行 #RRGGBB");
    }

    size_t w = (size_t)c->number(c->get(c->request, "width"));
    size_t h = (size_t)c->number(c->get(c->request, "height"));
    if (!w || !h || w > SIZE_MAX / 4 / h) return c->fail(c, "无效画幅");
    void *pixels = NULL;
    CTV image = c->buffer(c, w * h * 4, &pixels);
    if (!image || !pixels) return NULL;

    double sun_x = (double)w * c->number(c->get(values, "sun")) / 100.0;
    double radius = 0.135 * (w < h ? w : h);
    for (size_t x = 0; x < w; ++x) {
        double t = (x + 0.5) / w;
        double dx = x + 0.5 - sun_x;
        // Hold the ridgeline constant for a whole column. Heights are fractions of the frame.
        double edge[4];
        for (int i = 0; i < 4; ++i) {
            double p = 8 * t + 2.1 * i;
            edge[i] = h * (0.52 + 0.107*i + 0.069*sin(p) + 0.029*sin(2.7*p)
                           + 0.013*sin(7.4*p) + 0.006*sin(15*p));
        }
        for (size_t y = 0; y < h; ++y) {
            unsigned char *out = (unsigned char *)pixels + 4 * (y*w + x);
            double dy = y + 0.5 - h*0.355;
            double disc = clamp(radius + 0.5 - sqrt(dx*dx + dy*dy));
            double altitude = clamp(y / (0.56*h));
            for (int k = 0; k < 3; ++k) {
                double sky = blend(inks[0].rgb[k], inks[1].rgb[k], altitude);
                double value = blend(sky, inks[2].rgb[k], disc);
                for (int i = 0; i < 4; ++i) {
                    double ridge = blend(inks[3].rgb[k], inks[4].rgb[k], i/3.0);
                    value = blend(value, ridge, clamp(y + 1.0 - edge[i]));
                }
                out[k] = (unsigned char)(value + 0.5);
            }
            out[3] = 255;
        }
    }
    return image;
}
