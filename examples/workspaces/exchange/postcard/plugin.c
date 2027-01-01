#include <math.h>

typedef struct { double r, g, b; } RGB;
typedef struct { RGB sky, horizon, glow, sun, distant, near; } Palette;

static RGB mix(RGB a, RGB b, double k) {
    k = k < 0 ? 0 : k > 1 ? 1 : k;
    return (RGB){a.r + (b.r-a.r)*k, a.g + (b.g-a.g)*k, a.b + (b.b-a.b)*k};
}

static uint8_t component(double v) {
    return v < 0 ? 0 : v > 255 ? 255 : (uint8_t)v;
}

static double ridge(double x, int layer) {
    double f = 2.18 * layer;
    double wave = sin(6.7*x + f) + .43 * sin(17*x + f*2)
                + .22*sin(32*x - f) + .12*sin(79*x + f)
                + .04*sin(204*x - f) + .025*sin(593*x + f*5);
    return .51 + .078*layer + wave*.057 - .11 * fabs(x-.5);
}

CTV ct_render(CT *c, CTV values) {
    size_t w = c->number(c->get(c->request, "width"));
    size_t h = c->number(c->get(c->request, "height"));
    if (!w || !h || w > SIZE_MAX / 4 / h) return c->fail(c, "画幅无效");
    void *bytes;
    CTV out = c->buffer(c, w*h*4, &bytes);
    if (!out) return NULL;
    uint8_t *rgba = bytes;
    double x0 = c->number(c->get(values, "east")) / 100;
    double y0 = 1 - c->number(c->get(values, "altitude")) / 100;
    double radius = c->number(c->get(values, "radius")) / 100;
    const char *time = c->text(c->get(values, "time"));
    Palette p = time && !strcmp(time, "dusk")
        ? (Palette){{61,50,101}, {254,148,101}, {255,192,123}, {255,238,184}, {222,109,98}, {27,23,57}}
        : (Palette){{80,149,166}, {254,207,160}, {255,225,177}, {255,248,213}, {152,166,152}, {14,39,60}};

    for (size_t i = 0; i < w; ++i) {
        double x = (i + .5) / w;
        double dx = (x - x0) * w / h;
        double edges[7];
        for (int z=0; z<7; ++z) edges[z] = ridge(x, z);
        for (size_t j = 0; j < h; ++j) {
            double y = (j + .5) / h;
            double dy = y - y0;
            double distance = sqrt(dx*dx + dy*dy);
            RGB col = mix(p.sky, p.horizon, y * 1.85);
            col = mix(col, p.glow, .8 - 1.7*distance);
            col = mix(col, p.sun, (radius - distance)*h + .5);
            for (int z=0; z<7; ++z) {
                double edge = y - edges[z];
                if (edge*h < -.5) continue;
                RGB land = mix(p.distant, p.near, .05 + z*.158 - .74*edge);
                col = mix(col, land, edge*h + .5);
            }
            // Paper grain is a deterministic function of pixel coordinates.
            uint32_t grain = (uint32_t)i * 374761393u + (uint32_t)j * 668265263u;
            grain = (grain ^ (grain >> 13)) * 1274126177u;
            double tint = ((grain >> 24) - 127.5) * .046;
            uint8_t *pixel = rgba + 4 * (j*w+i);
            pixel[0] = component(col.r + tint);
            pixel[1] = component(col.g + tint);
            pixel[2] = component(col.b + tint);
            pixel[3] = 255;
        }
    }
    return out;
}
