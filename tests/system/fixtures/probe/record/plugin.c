#include "Cutrans.h"

CTV ct_render(CT *c, CTV values) {
    CTV live = c->read(c, c->number(c->get(values, "source")), NULL);
    if (!live) return NULL;
    CTV result = c->clone(c, live);
    c->put(c, result, "saved", c->get(values, "saved"));
    c->put(c, result, "savedOrder", c->get(values, "savedOrder"));
    return result;
}

CTV ct_action(CT *c, const char *name, CTV values, CTV args) {
    CTV live = c->read(c, c->number(c->get(values, "source")), args);
    if (!live) return NULL;
    CTV next = c->clone(c, values);
    if (c->number(c->get(args, "order"))) {
        c->put(c, next, "savedOrder", c->get(live, "keys"));
    } else {
        c->put(c, next, "saved", c->at(c->get(live, "levels"), 0));
    }
    return next;
}
