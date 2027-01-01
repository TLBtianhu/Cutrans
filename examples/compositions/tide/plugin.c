#include "Cutrans.h"

typedef struct { double r, g, b; } Color;
typedef struct { Color sky, haze, sun, far, near, deep; } Palette;

static const Palette dusk = {
    {63, 70, 133}, {253, 138, 104}, {255, 232, 158},
    {143, 83, 117}, {63, 52, 94}, {24, 29, 69}
};
static const Palette dawn = {
    {24, 100, 135}, {248, 209, 167}, {255, 251, 211},
    {90, 147, 155}, {40, 90, 117}, {10, 49, 78}
};

static double limit(double x, double lo, double hi) {
    return x < lo ? lo : x > hi ? hi : x;
}
static double absd(double x) { return x < 0 ? -x : x; }
static double number(CT *c, CTV v, const char *key) { return c->number(c->get(v, key)); }
static Color mix(Color a, Color b, double t) {
    t = limit(t, 0, 1);
    return (Color){a.r + t*(b.r - a.r), a.g + t*(b.g - a.g), a.b + t*(b.b - a.b)};
}

// 山脊用等距控制点插值，海面的水平短线由所在行决定，取帧顺序不影响画面。
static double ridge(double x, const double *points, int count) {
    double u = limit(x * (count - 1), 0, count - 1);
    int i = (int)u;
    return i == count - 1 ? points[i] : points[i] + (u - i) * (points[i+1] - points[i]);
}
static Color landscape(Palette p, double x, double y, double dx, double dy, double radius) {
    static const double far[] = {.45,.52,.50,.61,.66,.63,.59,.51,.54,.42,.48,.44};
    static const double near[] = {.55,.59,.60,.63,.68,.72,.72,.70,.66,.65,.6,.61,.57};
    if (y < .68) {
        double rr = (dx*dx + dy*dy) / (radius*radius);
        Color sky = mix(p.sky, p.haze, y/.68);
        sky = mix(sky, p.sun, .45 / (1 + rr));
        sky = mix(sky, p.sun, (1 - rr) * 25 + .5);
        if (y >= ridge(x, far, 12)) sky = p.far;
        if (y >= ridge(x, near, 13)) sky = p.near;
        return sky;
    }
    double depth = (y - .68) / .32;
    int line = (int)(depth * 60);
    double ripple = ((line*37 + line*line*7) % 31) / 30.;
    Color sea = mix(p.far, p.deep, .24 + .8*depth - .1*ripple);
    double strip = absd(dx/radius + .4*(ripple - .5));
    double reflection = 1 / (1 + strip*strip*2);
    double glint = (line % 3 == 0 && strip < .24 + ripple) ? .68 : .18;
    return mix(sea, p.sun, glint * reflection * (1 - depth*.9));
}

// 两个编辑器和最终投影共用一个绘制函数。只有编辑图应用取景变换。
static CTV paint(CT *c, CTV v, CTV view) {
    size_t w = (size_t)number(c, c->request, "width");
    size_t h = (size_t)number(c, c->request, "height");
    if (!w || !h || w > SIZE_MAX / 4 / h) return c->fail(c, "无效的海景画幅");
    const char *light = c->text(c->get(v, "light"));
    Palette palette = light && !strcmp(light, "破晓") ? dawn : dusk;
    double sx = number(c, v, "east") / 100, sy = number(c, v, "down") / 100;
    double radius = number(c, v, "size") / 100;
    double pan = view ? number(c, view, "pan") / 100 : 0;
    double zoom = view ? number(c, view, "zoom") : 1;
    int guides = view && number(c, view, "guides");
    void *bytes;
    CTV image = c->buffer(c, w*h*4, &bytes);
    if (!image) return NULL;
    uint8_t *data = bytes;
    double aspect = (double)w / h;
    for (size_t j = 0; j < h; j++) {
        double y = .5 + ((j + .5)/h - .5) / zoom;
        for (size_t i = 0; i < w; i++) {
            double x = .5 + ((i + .5)/w - .5) / zoom + pan;
            Color color = landscape(palette, x, y, (x - sx)*aspect, y - sy, radius);
            if (guides && (i == w/3 || i == 2*w/3 || j == h/3 || j == 2*h/3))
                color = mix(color, (Color){255,255,255}, .50);
            *data++ = (uint8_t)color.r;
            *data++ = (uint8_t)color.g;
            *data++ = (uint8_t)color.b;
            *data++ = 255;
        }
    }
    return image;
}

CTV ct_render(CT *c, CTV values) { return paint(c, values, NULL); }
CTV ct_draw(CT *c, CTV values, CTV view) { return paint(c, values, view); }

static int set_number(CT *c, CTV obj, const char *key, double value) {
    CTV n = c->num(c, value);
    if (!n) return 0;
    c->put(c, obj, key, n);
    return 1;
}
CTV ct_interact(CT *c, CTV values, CTV view, CTV event, CTV gesture) {
    CTV reply = c->object(c);
    if (!reply) return NULL;
    const char *phase = c->text(c->get(event, "phase"));
    if (phase && !strcmp(phase, "down")) {
        gesture = c->object(c);
        if (!gesture) return NULL;
        c->put(c, gesture, "originX", c->get(event, "x"));
        c->put(c, gesture, "originY", c->get(event, "y"));
        c->put(c, gesture, "width", c->get(event, "width"));
        c->put(c, gesture, "height", c->get(event, "height"));
        c->put(c, gesture, "zoom", c->get(view, "zoom"));
        c->put(c, gesture, "pan", c->get(view, "pan"));
        c->put(c, reply, "gesture", gesture);
    }
    double w = number(c, gesture, "width"), h = number(c, gesture, "height");
    double pan = number(c, gesture, "pan"), zoom = number(c, gesture, "zoom");
    if (!w || !h || !zoom) return c->fail(c, "缺少按下时的取景参数");
    double x = number(c, event, "x"), y = number(c, event, "y");
    // 命中的区域由按下时的位置决定。即使拖动越过海平线也不切换工具。
    if ((number(c, gesture, "originY")/h - .5) / zoom >= .18) {
        CTV next = c->clone(c, view);
        double offset = (number(c, gesture, "originX") - x) * 100 / (w * zoom);
        if (!next || !set_number(c, next, "pan", limit(pan + offset, -30, 30))) return NULL;
        c->put(c, reply, "view", next);
    } else {
        CTV next = c->clone(c, values);
        double east = 50 + (x/w - .5) * 100 / zoom + pan;
        double down = 50 + (y/h - .5) * 100 / zoom;
        if (!next || !set_number(c, next, "east", limit(east, 0, 100)) ||
            !set_number(c, next, "down", limit(down, 0, 68))) return NULL;
        c->put(c, reply, "values", next);
    }
    return reply;
}
