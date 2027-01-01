#include "Cutrans.h"
#include <math.h>

CTV ct_render(CT *c, CTV values) {
    size_t w = c->number(c->get(c->request, "width"));
    size_t h = c->number(c->get(c->request, "height"));
    double t = c->number(c->get(c->request, "t"));
    int sail = c->number(c->get(values, "sail")) != 0;
    uint64_t id = c->number(c->get(values, "source"));
    CTV scene = c->read(c, id, NULL);
    if (!scene) return NULL;
    size_t length;
    const void *background = c->data(scene, &length);
    if (!background || length != w*h*4) return c->fail(c, "expected carry.image");
    void *output;
    CTV frame = c->buffer(c, length, &output);
    if (!frame) return NULL;
    memcpy(output, background, length);
    double x0 = 0.68 + 0.06*sin(0.31*t);
    double y0 = 0.79 + 0.009*sin(1.4*t);
    for (size_t j = 0; j < h; ++j) {
        double y = y0 - (j+0.5)/h;
        if (y < -0.12 || y > 0.28) continue;
        double wave = sin(8*y*h + t);
        for (size_t i = 0; i < w; ++i) {
            double x = ((i+0.5)/w - x0)*w/h;
            int hull = y > 0 && y < 0.035 && fabs(x) < 0.102 + y*1.3;
            int mast = y >= 0.035 && y < 0.28 && fabs(x) < 0.003;
            int canvas = sail && y >= 0.052 &&
                ((x < -0.008 && y < 0.264+x*2.1) || (x > 0.008 && y < 0.242-x*1.65));
            int reflection = y <= 0 && fabs(x) < 0.074+0.55*y+0.035*wave && wave > -0.15;
            if (!(hull || mast || canvas || reflection)) continue;
            uint8_t *p = (uint8_t *)output + 4*(j*w+i);
            p[0] = canvas ? 245 : 18;
            p[1] = canvas ? (x > 0 ? 155 : 202) : 24;
            p[2] = canvas ? 98 : 49;
            p[3] = 255;
        }
    }
    return frame;
}
