#include "Cutrans.h"

CTV ct_render(CT *c, CTV values) {
    CTV runs = c->get(values, "runs"), result = c->object(c), items = c->array(c);
    const char *setting = c->text(c->get(values, "sides"));
    if (!setting || !result || !items) return NULL;
    int sides = !strcmp(setting, "duplex") ? 2 : 1;
    uint64_t total = (uint64_t)c->number(c->get(values, "reserve"));
    // Keep document order. A blank back must not receive the first page of the next copy.
    for (size_t i = 0; i < c->count(runs); ++i) {
        CTV run = c->at(runs, i);
        if (!c->number(c->get(run, "active"))) continue;
        int pages = c->number(c->get(run, "pages"));
        int copies = c->number(c->get(run, "copies"));
        int sheets = ((pages + sides - 1) / sides) * copies;
        CTV item = c->object(c);
        if (!item) return NULL;
        c->put(c, item, "key", c->get(run, "$id"));
        c->put(c, item, "name", c->get(run, "name"));
        c->put(c, item, "sheets", c->num(c, sheets));
        c->append(c, items, item);
        total += sheets;
    }
    c->put(c, result, "items", items);
    c->put(c, result, "sheets", c->num(c, (double)total));
    return result;
}
