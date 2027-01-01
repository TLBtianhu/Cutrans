#include "Cutrans.h"

typedef struct { double r, g, b; } RGB;

static double absval(double x) { return x < 0 ? -x : x; }
static double unit(double x) { return x < 0 ? 0 : x > 1 ? 1 : x; }
static RGB mix(RGB a, RGB b, double t) {
    t = unit(t);
    return (RGB){a.r + t * (b.r - a.r), a.g + t * (b.g - a.g), a.b + t * (b.b - a.b)};
}

static double ridge(double x, const double *heights, size_t n) {
    double pos = x * (n - 1);
    size_t i = (size_t)pos;
    return heights[i] + (pos - i) * (heights[i + 1] - heights[i]);
}

static double button_size(double w, double h) {
    return (w < h ? w : h) * .15;
}

static CTV scene(CT *c, CTV values, CTV view) {
    size_t w = (size_t)c->number(c->get(c->request, "width"));
    size_t h = (size_t)c->number(c->get(c->request, "height"));
    double sx = c->number(c->get(values, "x")), sy = c->number(c->get(values, "y"));
    const char *tone = c->text(c->get(values, "tone"));
    int dusk = tone && !strcmp(tone, "暮紫");
    int grid = view && c->number(c->get(view, "grid"));
    RGB top = dusk ? (RGB){42, 38, 102} : (RGB){78, 83, 140};
    RGB horizon = dusk ? (RGB){243, 133, 166} : (RGB){255, 163, 107};
    RGB light = {255, 240, 182}, shadow = {24, 36, 75};
    const double far[] = {.32,.46,.39,.51,.49,.55,.64,.54,.58,.46,.53,.39,.45};
    const double near[] = {.53,.58,.63,.66,.81,.83,.87,.79,.71,.73,.64,.57,.55};
    double radius = .119 * (w < h ? w : h);
    double side = button_size(w, h);
    void *bytes;
    CTV image = c->buffer(c, w * h * 4, &bytes);
    if (!image) return NULL;
    uint8_t *p = bytes;
    for (size_t j = 0; j < h; j++) {
        double y = (j + .5) / h, dy = (y - sy) * h;
        RGB sky = mix(top, horizon, y / .63);
        RGB sea = mix(top, shadow, (y - .7) / .3);
        double ripple = ((j * 173 + 7) % 47) / 47.;
        for (size_t i = 0; i < w; i++) {
            double x = (i + .5) / w, dx = (x - sx) * w;
            double d2 = (dx * dx + dy * dy) / (radius * radius);
            RGB col = mix(sky, horizon, .84 / (1 + .18 * d2));
            col = mix(col, light, .5 + (1 - d2) * radius * .5);
            col = mix(col, mix(top, horizon, .29), (y - ridge(x, far, 13)) * h + .5);
            if (y >= .70) {
                double shine = unit(1 - absval(dx / radius + .6 * ripple - .3));
                col = mix(sea, light, shine * ripple * unit((.72 - sy) * 4));
            }
            col = mix(col, shadow, (y - ridge(x, near, 13)) * h + .5);
            if (grid && (i == w/3 || i == 2*w/3 || j == h/3 || j == 2*h/3))
                col = mix(col, (RGB){255,255,255}, .67);
            if (view) {
                double a = (i + .5) / side - .82, b = (j + .5) / side - .82;
                if (a*a + b*b < .25) {
                    int line = (absval(absval(a) - .105) < .023 && absval(b) < .27)
                            || (absval(absval(b) - .105) < .023 && absval(a) < .27);
                    col = line != grid ? light : shadow;
                }
            }
            *p++ = (uint8_t)col.r;
            *p++ = (uint8_t)col.g;
            *p++ = (uint8_t)col.b;
            *p++ = 255;
        }
    }
    return image;
}

CTV ct_render(CT *c, CTV values) { return scene(c, values, NULL); }
CTV ct_draw(CT *c, CTV values, CTV view) { return scene(c, values, view); }

CTV ct_interact(CT *c, CTV values, CTV view, CTV event, CTV gesture) {
    CTV reply = c->object(c);
    if (!reply) return NULL;
    const char *phase = c->text(c->get(event, "phase"));
    double w = c->number(c->get(event, "width")), h = c->number(c->get(event, "height"));
    double x = c->number(c->get(event, "x")), y = c->number(c->get(event, "y"));
    if (!phase || w <= 0 || h <= 0) return c->fail(c, "缺少手势或画幅");
    if (!strcmp(phase, "down")) {
        double side = button_size(w, h);
        double a = x / side - .82, b = y / side - .82;
        if (a*a + b*b < .25) {
            CTV next = c->clone(c, view), key = c->object(c);
            CTV on = c->boolean(c, !c->number(c->get(view, "grid")));
            CTV lock = c->boolean(c, 1);
            if (!next || !key || !on || !lock) return NULL;
            c->put(c, next, "grid", on);
            c->put(c, key, "button", lock);
            c->put(c, reply, "view", next);
            c->put(c, reply, "gesture", key);
            return reply;
        }
    }
    // A press on the grid button stays a view operation even if released elsewhere.
    if (c->number(c->get(gesture, "button"))) return reply;
    CTV next = c->clone(c, values), nx = c->num(c, x/w), ny = c->num(c, y/h);
    if (!next || !nx || !ny) return NULL;
    c->put(c, next, "x", nx);
    c->put(c, next, "y", ny);
    c->put(c, reply, "values", next);
    return reply;
}
