#include "Cutrans.h"

// A separate composition makes the displayed position and the exported pixel testable.
// All sizes refer to image pixels. Only the editor adds the two tracking lines.
static CTV grid(CT *c, CTV values, int editing) {
    int w = (int)c->number(c->get(c->request, "width"));
    int h = (int)c->number(c->get(c->request, "height"));
    if (w <= 0 || h <= 0 || w > INT32_MAX / 4 / h)
        return c->fail(c, "无效的标记图尺寸");
    int x = (int)(w * c->number(c->get(values, "x")));
    int y = (int)(h * c->number(c->get(values, "y")));
    if (x == w) x--;
    if (y == h) y--;
    void *bytes = NULL;
    CTV image = c->buffer(c, 4u * w * h, &bytes);
    if (!image || !bytes) return NULL;
    uint8_t *p = bytes;
    for (int j = 0; j < h; j++) {
        for (int i = 0; i < w; i++) {
            int64_t dx = i - x, dy = j - y, d = dx * dx + dy * dy;
            unsigned color = 0x102c40;
            if (i % 32 == 0 || j % 32 == 0) color = 0x1b4554;
            if (i % 128 == 0 || j % 128 == 0) color = 0x2b6070;
            if (editing && (dx == 0 || dy == 0)) color = 0x65ddc5;
            if (d >= 144 && d <= 196) color = 0xf0f5e8;
            if (d <= 36) color = 0xffbe50;
            if (!d) color = 0xff632d;
            *p++ = (uint8_t)(color >> 16);
            *p++ = (uint8_t)(color >> 8);
            *p++ = (uint8_t)color;
            *p++ = 255;
        }
    }
    return image;
}

CTV ct_render(CT *c, CTV values) { return grid(c, values, 0); }
CTV ct_draw(CT *c, CTV values, CTV view) { return grid(c, values, 1); }

CTV ct_interact(CT *c, CTV values, CTV view, CTV event, CTV gesture) {
    CTV reply = c->object(c), next = c->clone(c, values);
    CTV x = c->num(c, c->number(c->get(event, "x")) / c->number(c->get(event, "width")));
    CTV y = c->num(c, c->number(c->get(event, "y")) / c->number(c->get(event, "height")));
    if (!reply || !next || !x || !y) return NULL;
    c->put(c, next, "x", x);
    c->put(c, next, "y", y);
    c->put(c, reply, "values", next);
    return reply;
}
