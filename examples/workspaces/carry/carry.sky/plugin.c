#include "Cutrans.h"
#include <math.h>

typedef struct { double r, g, b; } Color;

static Color mix(Color a, Color b, double x) {
    x = x < 0 ? 0 : x > 1 ? 1 : x;
    return (Color){a.r+(b.r-a.r)*x, a.g+(b.g-a.g)*x, a.b+(b.b-a.b)*x};
}

CTV ct_render(CT *c, CTV values) {
    size_t w = c->number(c->get(c->request, "width"));
    size_t h = c->number(c->get(c->request, "height"));
    double t = c->number(c->get(c->request, "t"));
    double position = c->number(c->get(values, "position"));
    int night = c->number(c->get(values, "night")) != 0;
    Color ink = night ? (Color){11,24,53} : (Color){47,49,93};
    Color sky = night ? (Color){75,151,180} : (Color){255,158,120};
    Color sun = night ? (Color){213,245,255} : (Color){255,241,188};
    Color haze = mix(sky, sun, 0.5);
    void *output;
    CTV image = c->buffer(c, w*h*4, &output);
    if (!image) return NULL;
    uint8_t *pixel = output;
    for (size_t j = 0; j < h; ++j) {
        double y = (j+0.5)/h;
        double line = sin(j * 130.0/h + 2*t) * sin(j * 311.0/h - t);
        Color row = y < 0.63 ? mix(ink, sky, y/0.50) : mix(haze, ink, (y-0.63)*3.15);
        if (y < 0.63) row = mix(row, haze, (y-0.5)*7.6);
        for (size_t i = 0; i < w; ++i) {
            double x = (i+0.5)/w, dx = (x-position)*w/h;
            double dy = y - (night ? 0.28 : 0.42);
            double d2 = dx*dx + dy*dy;
            Color color = mix(row, sun, 0.28/(1+64*d2));
            double radius = night ? 0.075 : 0.115;
            color = mix(color, sun, 0.5 + (radius*radius-d2)*h/(2*radius));
            if (y >= 0.63) {
                double ripple = fabs(dx + 0.04*line) - 0.075 - line*0.086;
                color = mix(row, sun, line > -0.35 ? 0.85-ripple*16 : 0);
            } else if (y > 0.32) {
                double ridge = sin(11*x) + 0.45*sin(28*x+0.2) + 0.08*sin(119*x);
                if (y > 0.49+0.069*ridge) color = mix(ink, sky, 0.54);
                if (y > 0.54+0.054*sin(10*x-2)+0.018*sin(31*x))
                    color = mix(ink, sky, 0.23);
            }
            *pixel++ = color.r; *pixel++ = color.g; *pixel++ = color.b; *pixel++ = 255;
        }
    }
    return image;
}
