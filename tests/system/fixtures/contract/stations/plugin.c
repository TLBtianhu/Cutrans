#include "query.h"

static CTV measure(CT *c, CTV values) {
    CTV rows = c->get(values, "rows"), keys = c->selectKeys(c, "/rows", selection(c, 1));
    if (!keys) return NULL;
    double sum = 0;
    for (size_t i = 0; i < c->count(keys); ++i) {
        CTV key = c->at(keys, i);
        CTV station = c->byKey(rows, c->text(key));
        if (!station) return c->fail(c, "选中测站不存在");
        sum += c->number(c->get(station, "signal"));
    }
    CTV result = c->object(c);
    c->put(c, result, "keys", keys);
    c->put(c, result, "sum", c->num(c, sum));
    return result;
}

CTV ct_render(CT *c, CTV values) {
    CTV result = measure(c, values);
    if (!result) return NULL;
    c->put(c, result, "saved", c->get(values, "saved"));
    return result;
}

CTV ct_action(CT *c, const char *name, CTV values, CTV args) {
    CTV result = measure(c, values);
    if (!result) return NULL;
    CTV next = c->clone(c, values);
    c->put(c, next, "saved", c->get(result, "sum"));
    return next;
}
