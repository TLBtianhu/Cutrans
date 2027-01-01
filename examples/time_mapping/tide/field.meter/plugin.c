#include "Cutrans.h"

// Records are evenly spaced in nominal pump seconds. Clamp beyond the log.
CTV ct_render(CT *c, CTV v) {
    CTV samples = c->get(v, "samples");
    double t = c->number(c->get(c->request, "t"));
    double index = t / c->number(c->get(v, "step"));
    size_t last = c->count(samples) - 1;
    index = index < 0 ? 0 : index > last ? last : index;
    size_t i = (size_t)index;
    double a = c->number(c->at(samples, i));
    double b = c->number(c->at(samples, i < last ? i+1 : i));
    CTV result = c->object(c);
    if (!result) return NULL;
    c->put(c, result, "recordSeconds", c->num(c, t));
    c->put(c, result, "microSiemensPerCm", c->num(c, a + (b-a)*(index-i)));
    return result;
}
