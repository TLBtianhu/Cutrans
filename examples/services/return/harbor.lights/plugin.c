#include "Cutrans.h"
#include <math.h>

enum { panes = 10, max_floors = 30 };

static double roof_y(double floors) {
    return .89 - .8 * floors / max_floors;
}

static void fill(unsigned char *im, int w, int h, double left, double top,
                 double right, double bottom, unsigned rgb) {
    int x0 = (int)fmax(0, round(left * w)), x1 = (int)fmin(w, round(right * w));
    int y0 = (int)fmax(0, round(top * h)), y1 = (int)fmin(h, round(bottom * h));
    for (int y = y0; y < y1; y++) {
        unsigned char *p = im + 4 * ((size_t)y * w + x0);
        for (int x = x0; x < x1; x++, p += 4) {
            p[0] = rgb >> 16;
            p[1] = rgb >> 8;
            p[2] = rgb;
            p[3] = 255;
        }
    }
}

static CTV paint(CT *c, CTV values, int handles) {
    int w = c->number(c->get(c->request, "width"));
    int h = c->number(c->get(c->request, "height"));
    if (w <= 0 || h <= 0) return c->fail(c, "需要正的图像宽高");
    void *memory = NULL;
    CTV image = c->buffer(c, (size_t)w * h * 4, &memory);
    if (!image || !memory) return NULL;
    for (int y = 0; y < h; y++) {
        double t = (double)y / h;
        unsigned rgb = 0x142344 + ((unsigned)(112 * t) << 16)
                        + ((unsigned)(80 * t) << 8) + (unsigned)(91 * t);
        fill(memory, w, h, 0, t, 1, (y + 1.) / h, rgb);
    }
    fill(memory, w, h, 0, .89, 1, 1, 0x142846);
    CTV blocks = c->get(values, "blocks");
    size_t count = c->count(blocks);
    for (size_t i = 0; i < count; i++) {
        CTV row = c->at(blocks, i);
        int floors = c->number(c->get(row, "floors"));
        int windows = floors * panes;
        int lit = (int)round(c->number(c->get(row, "lit")) * windows / 100);
        double top = roof_y(floors);
        fill(memory, w, h, (i + .085) / count, top, (i + .915) / count, .89, 0x081a30);
        for (int n = 0; n < windows; n++) {
            // 31 is coprime to each possible window count. Every rank occurs once.
            unsigned rank = (31 * n + 11 * i) % windows;
            double x = i + .12 + .076 * (n % panes);
            double y = roof_y(n / panes + .78);
            fill(memory, w, h, x / count, y, (x + .052) / count, y + .014,
                 (int)rank < lit ? 0xffd487 : 0x203554);
        }
        if (handles)
            fill(memory, w, h, (i + .35) / count, top - .018, (i + .65) / count, top, 0x77ffe0);
    }
    return image;
}

CTV ct_render(CT *c, CTV values) {
    return paint(c, values, 0);
}

CTV ct_draw(CT *c, CTV values, CTV view) {
    (void)view;
    return paint(c, values, 1);
}

CTV ct_interact(CT *c, CTV values, CTV view, CTV event, CTV gesture) {
    (void)view;
    CTV out = c->object(c), rows = c->get(values, "blocks");
    if (!out) return NULL;
    double y = c->number(c->get(event, "y")) / c->number(c->get(c->request, "height"));
    const char *phase = c->text(c->get(event, "phase"));
    if (!phase) return out;
    if (!strcmp(phase, "down")) {
        double column = c->number(c->get(event, "x")) * c->count(rows)
                        / c->number(c->get(c->request, "width"));
        if (column < 0 || column >= c->count(rows)) return out;
        CTV row = c->at(rows, (size_t)column);
        double original = c->number(c->get(row, "floors"));
        if (fabs(y - roof_y(original)) > .05 || fabs(column - floor(column) - .5) > .42)
            return out;
        CTV g = c->object(c);
        if (!g) return NULL;
        c->put(c, g, "key", c->get(row, "$id"));
        c->put(c, g, "y", c->num(c, y));
        c->put(c, g, "floors", c->num(c, original));
        c->put(c, out, "gesture", g);
    } else {
        const char *key = c->text(c->get(gesture, "key"));
        if (!key) return out;
        CTV old = c->byKey(rows, key);
        if (!old) return c->fail(c, "这栋楼已移除");
        double delta = (c->number(c->get(gesture, "y")) - y) * max_floors / .8;
        double floors = round(c->number(c->get(gesture, "floors")) + delta);
        CTV row = c->clone(c, old), copy = c->clone(c, rows), v = c->clone(c, values);
        if (!row || !copy || !v) return NULL;
        c->put(c, row, "floors", c->num(c, fmax(1, fmin(max_floors, floors))));
        c->setByKey(c, copy, key, row);
        c->put(c, v, "blocks", copy);
        c->put(c, out, "values", v);
    }
    return out;
}
