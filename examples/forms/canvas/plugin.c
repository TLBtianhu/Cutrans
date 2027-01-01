#include "Cutrans.h"

enum { source_width = 1920, source_height = 1080 };

static double field(CT *c, CTV obj, const char *key) {
    return c->number(c->get(obj, key));
}

static int put_number(CT *c, CTV obj, const char *key, double value) {
    CTV v = c->num(c, value);
    if (!v) return 0;
    c->put(c, obj, key, v);
    return 1;
}

// Keep the requested focus even where the crop has to stop at a source edge.
static int origin(double focus, int extent, int span) {
    int start = (int)(focus * extent + 0.5) - span / 2;
    if (start < 0) return 0;
    if (start + span > extent) return extent - span;
    return start;
}

CTV ct_render(CT *c, CTV values) {
    int zoom = (int)field(c, values, "zoom");
    if (zoom < 1 || zoom > 6) return c->fail(c, "放大倍数需为 1 至 6 的整数");
    int w = source_width / zoom, h = source_height / zoom;
    CTV box = c->object(c);
    if (!box ||
        !put_number(c, box, "left", origin(field(c, values, "x"), source_width, w)) ||
        !put_number(c, box, "top", origin(field(c, values, "y"), source_height, h)) ||
        !put_number(c, box, "width", w) || !put_number(c, box, "height", h))
        return NULL;
    return box;
}

CTV ct_interact(CT *c, CTV values, CTV view, CTV event, CTV gesture) {
    // Each point is an absolute position in the original observation.
    double w = field(c, event, "width"), h = field(c, event, "height");
    if (w <= 0 || h <= 0) return c->fail(c, "取景画幅需为正数");
    CTV next = c->clone(c, values), result = c->object(c);
    if (!next || !result ||
        !put_number(c, next, "x", field(c, event, "x") / w) ||
        !put_number(c, next, "y", field(c, event, "y") / h))
        return NULL;
    c->put(c, result, "values", next);
    return result;
}

typedef struct { uint8_t r, g, b, a; } Color;

static Color mix(Color a, Color b, double t) {
    return (Color){a.r + (b.r - a.r) * t, a.g + (b.g - a.g) * t,
                   a.b + (b.b - a.b) * t, 255};
}

static double magnitude(double x) { return x < 0 ? -x : x; }

static int on_guide(double position, double span) {
    double first = position - span / 3, second = position - 2 * span / 3;
    return (first >= -.5 && first < .5) || (second >= -.5 && second < .5);
}

// Illustrative landscape only. The projection remains a pixel rectangle.
static Color landscape(double x, double y, double aspect) {
    Color sky = {76, 107, 162, 255}, dawn = {254, 188, 134, 255};
    Color hill = {90, 94, 149, 255}, cliff = {44, 61, 109, 255};
    double dx = (x - .72) * aspect, dy = y - .33;
    if (y > .97 - .48 * x || y > .62 + .72 * x) return cliff;
    if (y > .29 + 1.05 * magnitude(x - .30) ||
        y > .43 + .56 * magnitude(x - .59)) return hill;
    if (y > .64) return mix((Color){180, 159, 172, 255}, cliff, (y - .64) / .36);
    if (dx * dx + dy * dy < .012) return (Color){255, 237, 179, 255};
    return mix(sky, dawn, y / .64);
}

CTV ct_draw(CT *c, CTV values, CTV view) {
    CTV box = c->preview(c);
    if (!box) return NULL;
    size_t w = (size_t)field(c, c->request, "width");
    size_t h = (size_t)field(c, c->request, "height");
    if (!w || !h || w > SIZE_MAX / sizeof(Color) / h)
        return c->fail(c, "无效画布尺寸");
    void *bytes;
    CTV image = c->buffer(c, w * h * sizeof(Color), &bytes);
    if (!image) return NULL;
    Color *out = bytes;
    double left = field(c, box, "left") * w / source_width;
    double top = field(c, box, "top") * h / source_height;
    double bw = field(c, box, "width") * w / source_width;
    double bh = field(c, box, "height") * h / source_height;
    double fx = field(c, values, "x") * w, fy = field(c, values, "y") * h;
    int guides = field(c, view, "guides") != 0;
    Color ink = {10, 17, 32, 255}, white = {255, 255, 255, 255};
    for (size_t row = 0; row < h; ++row) {
        for (size_t col = 0; col < w; ++col) {
            double x = col + .5, y = row + .5;
            double u = x - left, v = y - top;
            Color pixel = landscape(x / w, y / h, (double)w / h);
            if (u < 0 || v < 0 || u >= bw || v >= bh)
                pixel = mix(pixel, ink, .65);
            else if (u < 1 || v < 1 || bw - u <= 1 || bh - v <= 1)
                pixel = white;
            else if (guides && (on_guide(u, bw) || on_guide(v, bh)))
                pixel = mix(pixel, white, .45);
            double d2 = (x - fx) * (x - fx) + (y - fy) * (y - fy);
            if (d2 <= 36) pixel = d2 <= 16 ? white : ink;
            *out++ = pixel;
        }
    }
    return image;
}
