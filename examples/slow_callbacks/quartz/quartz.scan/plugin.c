#include "Cutrans.h"
#include "media/Location.h"
#include <math.h>
#include <time.h>
#include <errno.h>
#include <stdio.h>
#include <unistd.h>

static double map_time(double t, double a, int reverse) {
    return reverse ? 2*t / (1 + sqrt(1 + 4*a*fabs(t))) : t*(1 + a*fabs(t));
}

CTV ct_render(CT *c, CTV values) {
    double a = c->number(c->get(values, "ramp"));
    double t = c->number(c->get(c->request, "t"));
    CTV q = c->clone(c, c->request);
    CTV age = c->num(c, map_time(t, a, 0));
    if (!q || !age) return NULL;
    c->put(c, q, "t", age);
    CTV sample = c->read(c, (uint64_t)c->number(c->get(values, "record")), q);
    if (!sample) return NULL;
    CTV out = c->clone(c, sample);
    if (!out) return NULL;
    c->put(c, out, "bands", c->get(values, "bands"));
    c->put(c, out, "heated", c->get(values, "heated"));
    return out;
}

// Test probe only. Timestamps never enter the projection or the location.
static void mark(const char *event) {
    struct timespec now;
    clock_gettime(CLOCK_REALTIME, &now);
    char buf[96];
    int n = snprintf(buf, sizeof(buf), "QUARTZ %s %lld%09ld\n",
                     event, (long long)now.tv_sec, now.tv_nsec);
    if (n > 0 && n < (int)sizeof(buf)) (void)write(2, buf, (size_t)n);
}

CTV ct_locate(CT *c, CTV values) {
    CTV input=ct_media_position(c);
    if (!input) return c->fail(c,"媒体位置无效");
    CTV list = c->array(c);
    if (!list || c->get(c->request, "branch")) return list;
    double a = c->number(c->get(values, "ramp"));
    double t = c->number(c->get(input, "t"));
    int back = c->number(c->get(c->request, "reverse")) != 0;
    mark("begin");
    struct timespec delay = {5, 0};
    while (nanosleep(&delay, &delay) != 0) {
        if (errno != EINTR) return c->fail(c, "无法模拟慢定位");
    }
    CTV p = ct_media_time(c, map_time(t, a, back));
    if (!p) return NULL;
    c->append(c, list, p);
    mark("end");
    return list;
}

// Treat each visible hexagon as six triangular sectors of one polished slice.
CTV ct_play(CT *c, CTV section) {
    size_t w = (size_t)c->number(c->get(c->request, "width"));
    size_t h = (size_t)c->number(c->get(c->request, "height"));
    if (!w || !h || w > SIZE_MAX / h / 4) return NULL;
    double scale = fmin(w, h) * 0.45;
    double r = c->number(c->get(section, "radius"));
    double radius = scale * (1 - 0.22/(r+0.01));
    double bands = c->number(c->get(section, "bands"));
    int warm = c->number(c->get(section, "heated")) != 0;
    void *raw = NULL;
    CTV image = c->buffer(c, w*h*4, &raw);
    if (!image || !raw) return NULL;
    uint8_t *pixels = raw;
    for (size_t y = 0; y < h; ++y) {
        for (size_t x = 0; x < w; ++x) {
            double u = (x+0.5-w*0.5)/radius, v = (y+0.5-h*0.5)/radius;
            double d = fmax(fabs(u), fabs(u)*0.5 + fabs(v)*0.8660254);
            double p = d*bands, f = p - floor(p);
            double shine = 0.16 + 0.5*f*f + 0.17*(1-d) + 0.08*(u-v);
            if (f > 0.94 || d > 0.985) shine = 0.96;
            if (d > 1) shine = 0;
            *pixels++ = 14 + (warm ? 237 : 128)*shine;
            *pixels++ = 22 + (warm ? 140 : 223)*shine;
            *pixels++ = 36 + (warm ? 54 : 214)*shine;
            *pixels++ = 255;
        }
    }
    return image;
}
