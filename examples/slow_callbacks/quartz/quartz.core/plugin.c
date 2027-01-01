#include "Cutrans.h"
#include <math.h>

CTV ct_render(CT *c, CTV values) {
    double t = c->number(c->get(c->request, "t"));
    double k = c->number(c->get(values, "growth"));
    CTV out = c->object(c);
    CTV radius = c->num(c, 0.36 + k * sqrt(fmax(0, t)));
    if (!out || !radius) return NULL;
    c->put(c, out, "radius", radius);
    c->put(c, out, "age", c->get(c->request, "t"));
    return out;
}
