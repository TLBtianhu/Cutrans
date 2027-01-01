#include "query.h"

static CTV heights(CT *c, CTV values) {
    uint64_t source = c->number(c->get(values, "source"));
    CTV items = c->catalogQuery(c, source, "stations", selection(c, 0));
    if (!items) return NULL;
    double sum = 0;
    for (size_t i = 0; i < c->count(items); ++i)
        sum += c->number(c->get(c->at(items, i), "height"));
    CTV result = c->object(c);
    c->put(c, result, "items", items);
    c->put(c, result, "sum", c->num(c, sum));
    return result;
}

CTV ct_render(CT *c, CTV values) {
    if (c->number(c->get(c->request, "sample")))
        return c->read(c, c->number(c->get(values, "source")), c->object(c));
    CTV result = heights(c, values);
    if (!result) return NULL;
    c->put(c, result, "saved", c->get(values, "saved"));
    return result;
}

CTV ct_action(CT *c, const char *name, CTV values, CTV args) {
    CTV result = heights(c, values);
    if (!result) return NULL;
    CTV next = c->clone(c, values);
    c->put(c, next, "saved", c->get(result, "sum"));
    return next;
}
