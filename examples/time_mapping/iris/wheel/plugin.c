#include "Cutrans.h"
#include "media/Region.h"
#include <math.h>

// Asymmetric reference marks make a full revolution unambiguous.
CTV ct_render(CT *c, CTV values) {
    CTV q = c->request;
    size_t w = (size_t)c->number(c->get(q,"width"));
    size_t h = (size_t)c->number(c->get(q,"height"));
    double phase = 6.283185307179586 * c->number(c->get(values,"rps")) * c->number(c->get(q,"t"));
    double co = cos(phase), si = sin(phase);
    CTRegion tile;
    if (!ct_region(c,q,&tile)) return c->fail(c,"画面区域无效");
    void *memory;
    CTV frame = c->buffer(c, (size_t)tile.width*tile.height*4, &memory);
    if (!frame || !memory) return NULL;
    uint8_t *p = memory;
    double scale = 2.0 / (double)(w < h ? w : h);
    for (size_t j = tile.y; j < tile.y+tile.height; ++j) {
        for (size_t i = tile.x; i < tile.x+tile.width; ++i) {
            double x = (i + .5 - w*.5) * scale, y = (j + .5 - h*.5) * scale;
            double u = x*co + y*si, v = y*co - x*si, r2 = u*u + v*v;
            unsigned color = 0x0d1828;
            if (r2 <= .85) color = 0x184156;
            if (r2 <= .76) color = 0x0b293e;
            if ((r2 > .55 && r2 < .57) || (r2 > .82 && r2 < .84)) color = 0x81c7cc;
            if (r2 < .73 && (fabs(v) < .075 || fabs(u) < .075)) color = 0x49d7bc;
            if (u > 0 && u < .7 && fabs(v) < .14) color = 0xff744e;
            if ((u-.68)*(u-.68)+v*v < .03) color = 0xffba5e;
            if (r2 < .035) color = 0xf6f3d8;
            if (r2 < .007) color = 0x082036;
            *p++ = color >> 16; *p++ = color >> 8; *p++ = color; *p++ = 255;
        }
    }
    return frame;
}
