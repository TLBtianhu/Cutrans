#include "Cutrans.h"

CTV ct_validate(CT *c, CTV values) {
    if (c->number(c->get(values, "scale")) == 0) return c->str(c, "系数不能为零");
    return NULL;
}

CTV ct_render(CT *c, CTV values) {
    uint64_t source = (uint64_t)c->number(c->get(values, "source"));
    uint64_t other = (uint64_t)c->number(c->get(values, "other"));
    // Deliberately try reading a numeric field as a reference in the negative test.
    CTV upstream = c->read(c, other ? other : source, NULL);
    if (!upstream) return NULL;
    double fraction = c->number(c->get(upstream, "fraction"));
    CTV result = c->object(c);
    c->put(c, result, "fraction", c->num(c, fraction * c->number(c->get(values, "scale"))));
    return result;
}

CTV ct_action(CT *c, const char *name, CTV values, CTV args) {
    CTV upstream = c->read(c, (uint64_t)c->number(c->get(args, "meter")), NULL);
    if (!upstream) return NULL;
    CTV result = c->clone(c, values);
    c->put(c, result, "scale", c->get(upstream, "fraction"));
    return result;
}
