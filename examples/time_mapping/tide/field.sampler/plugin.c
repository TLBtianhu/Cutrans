#include "Cutrans.h"
#include "media/Location.h"
#include <math.h>

typedef struct {
    double offset, ramp, restart, held, flushed;
} Pump;

static Pump pump(CT *c, CTV v) {
    double offset = c->number(c->get(v, "offset"));
    double ramp = c->number(c->get(v, "ramp"));
    double held = offset + ramp * 0.5;
    return (Pump){offset, ramp, ramp + c->number(c->get(v, "hold")),
                  held, held + c->number(c->get(v, "flush"))};
}

// Integrated flow in nominal seconds. A single instant models the purge.
static double progress(Pump p, double t) {
    if (t < p.ramp) return p.offset + t * t / (2 * p.ramp);
    if (t < p.restart) return p.held;
    return p.flushed + (t - p.restart);
}

CTV ct_render(CT *c, CTV v) {
    double t = c->number(c->get(c->request, "t"));
    if (t < 0) return c->fail(c, "泵尚未启动");
    CTV request = c->clone(c, c->request);
    if (!request) return NULL;
    c->put(c, request, "t", c->num(c, progress(pump(c,v), t)));
    return c->read(c, (uint64_t)c->number(c->get(v,"source")), request);
}

CTV ct_locate(CT *c, CTV v) {
    CTV input=ct_media_position(c);
    if (!input) return c->fail(c,"媒体位置无效");
    Pump p = pump(c, v);
    CTV q = c->request, hits = c->array(c);
    if (!hits || c->get(q, "branch")) return hits;
    double t = c->number(c->get(input, "t")), end = 0;
    if (t < 0) return hits;
    if (!c->number(c->get(q, "reverse"))) {
        t = progress(p,t);
    } else if (t < p.offset) {
        return hits;
    } else if (t < p.held) {
        t = sqrt(2 * p.ramp * (t - p.offset));
    } else if (t == p.held) {
        t = p.ramp;
        end = p.restart;
    } else if (t < p.flushed) {
        return hits;
    } else {
        t = p.restart + (t - p.flushed);
    }
    CTV position = end ? ct_media_interval(c, t, end) : ct_media_time(c, t);
    if (!position) return NULL;
    c->append(c, hits, position);
    return hits;
}
