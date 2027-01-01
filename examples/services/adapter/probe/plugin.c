#include "Cutrans.h"

// A two-colour step chart and a one-sample impulse at t=0 share one parameter.
static CTV chart(CT *c, double level) {
    size_t w = (size_t)c->number(c->get(c->request, "width"));
    size_t h = (size_t)c->number(c->get(c->request, "height"));
    void *pixels;
    CTV image = c->buffer(c, w * h * 4, &pixels);
    if (!image) return NULL;
    uint8_t *p = pixels;
    for (size_t y = 0; y < h; ++y) {
        for (size_t x = 0; x < w; ++x) {
            int lit = x < level * w;
            *p++ = lit ? 34 : 23;
            *p++ = lit ? 193 : 34;
            *p++ = lit ? 165 : 55;
            *p++ = 255;
        }
    }
    return image;
}

CTV ct_render(CT *c, CTV values) {
    double level = c->number(c->get(values, "level"));
    CTV image = chart(c, level);
    if (!image) return NULL;
    size_t frames = (size_t)c->number(c->get(c->request, "frames"));
    void *samples;
    CTV pcm = c->buffer(c, frames * sizeof(float), &samples);
    if (!pcm) return NULL;
    double offset = -c->number(c->get(c->request, "t")) * c->number(c->get(c->request, "rate"));
    if (offset >= 0 && offset < frames) ((float *)samples)[(size_t)offset] = (float)level;
    CTV audio = c->object(c), av = c->object(c);
    if (!audio || !av) return NULL;
    c->put(c, audio, "pcm", pcm);
    c->put(c, audio, "channels", c->num(c, 1));
    c->put(c, audio, "latency", c->num(c, 0));
    c->put(c, av, "image", image);
    c->put(c, av, "audio", audio);
    return av;
}

CTV ct_draw(CT *c, CTV values, CTV view) {
    return chart(c, c->number(c->get(values, "level")));
}

CTV ct_interact(CT *c, CTV values, CTV view, CTV event, CTV gesture) {
    CTV result = c->object(c), next = c->clone(c, values);
    if (!result || !next) return NULL;
    if (!strcmp(c->text(c->get(event, "phase")), "down")) {
        gesture = c->object(c);
        if (!gesture) return NULL;
        c->put(c, gesture, "width", c->get(c->request, "width"));
        c->put(c, result, "gesture", gesture);
    }
    double w = c->number(c->get(gesture, "width"));
    if (w <= 0) return c->fail(c, "Missing chart width");
    c->put(c, next, "level", c->num(c, c->number(c->get(event, "x")) / w));
    c->put(c, result, "values", next);
    return result;
}
