#include "Cutrans.h"

CTV ct_render(CT *c, CTV values) {
    CTV am = c->get(values, "am"), pm = c->get(values, "pm");
    CTV daily = c->clone(c, values);
    if (!daily) return NULL;
    c->put(c, daily, "seats", c->num(c, c->number(am) + c->number(pm)));
    return daily;
}
