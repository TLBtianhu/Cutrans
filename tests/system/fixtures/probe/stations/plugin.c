#include "Cutrans.h"

// Explicit keys use request order. A full sample also depends on table order.
CTV ct_render(CT *c, CTV values) {
    CTV rows = c->get(values, "rows"), keys = c->get(c->request, "keys");
    int order = c->number(c->get(c->request, "order")) != 0;
    int all = order || !c->count(keys);
    CTV result = c->object(c), list = c->array(c);
    for (size_t i = 0; i < c->count(all ? rows : keys); ++i) {
        CTV row = all ? c->at(rows, i) : c->byKey(rows, c->text(c->at(keys, i)));
        if (!row) return c->fail(c, "测点不存在");
        c->append(c, list, c->get(row, order ? "$id" : "level"));
    }
    c->put(c, result, order ? "keys" : "levels", list);
    return result;
}
