#include "Cutrans.h"
#include "media/Region.h"
#include <math.h>

CTV ct_render(CT *c, CTV values) {
    (void)values;
    CTV q = c->request;
    int w = (int)c->number(c->get(q, "width"));
    int h = (int)c->number(c->get(q, "height"));
    double t = c->number(c->get(q, "t"));
    double phase = t / 2 - floor(t / 2);
    CTRegion tile;
    if (!ct_region(c,q,&tile)) return c->fail(c,"画面区域无效");
    void *dst;
    CTV result = c->buffer(c, (size_t)tile.width * tile.height * 4, &dst);
    if (!result) return NULL;
    unsigned char *p = dst;
    const unsigned char colors[][3] = {{86,219,197}, {251,194,100}, {237,104,98}};
    for (int y = tile.y; y < tile.y+tile.height; y++) {
        double v = (y + .5) / h * 3;
        int lane = (int)v;
        double dv = (v - lane - .5) * 4;
        double center = phase + .36 - .086 * lane;
        center -= floor(center);
        for (int x = tile.x; x < tile.x+tile.width; x++, p += 4) {
            double u = (x + .5) / w;
            double du = (u - center) * 18;
            int grid = v - lane < .018 || (u * 20 - floor(u * 20)) < .022;
            p[0] = grid ? 49 : 18;
            p[1] = grid ? 70 : 32;
            p[2] = grid ? 93 : 49;
            if (du*du + dv*dv < 1) memcpy(p, colors[lane], 3);
            if (fabs(u - .5) < .002) p[0] = p[1] = p[2] = 245;
            if (y == 0) {
                p[0] = (unsigned char)(phase * 256);
                p[1] = (unsigned char)x;
                p[2] = (unsigned char)(x >> 8);
            }
            p[3] = 255;
        }
    }
    return result;
}
