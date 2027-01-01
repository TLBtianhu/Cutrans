#include "Cutrans.h"

// Match the independent application's floating point mode.
#pragma STDC FP_CONTRACT OFF
#include "orbit.c"

CTV ct_render(CT *c, CTV values) {
    double w = c->number(c->get(c->request, "width"));
    double h = c->number(c->get(c->request, "height"));
    double t = c->number(c->get(c->request, "t"));
    double tilt = c->number(c->get(values, "tilt"));
    if (!(w >= 1 && h >= 1 && w <= 8192 && h <= 8192) || !isfinite(t))
        return c->fail(c, "Orbit 需要有限时间和 1 至 8192 像素的宽高");
    size_t pitch = (size_t)w * 4;
    void *pixels = NULL;
    CTV image = c->buffer(c, pitch * (size_t)h, &pixels);
    if (!image || !pixels) return c->fail(c, "Orbit 无法分配 RGBA 输出");
    orbit_draw(pixels, pitch, (int)w, (int)h, t, tilt);
    return image;
}
