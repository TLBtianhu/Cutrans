#include "Cutrans.h"

static CTV read_order(CT *c, uint64_t source) {
    CTV request = c->object(c);
    c->put(c, request, "order", c->boolean(c, 1));
    return c->read(c, source, request);
}

CTV ct_render(CT *c, CTV values) {
    uint64_t source = c->number(c->get(values, "source"));
    const char *format = c->format(c, source);
    if (!format || strcmp(format, "probe.points")) return c->fail(c, "测点格式错误");
    if (c->number(c->get(c->request, "catalog"))) {
        CTV items = c->catalog(c, source, "stations");
        if (!items) return NULL;
        CTV result = c->object(c);
        c->put(c, result, "items", items);
        return result;
    }
    if (c->number(c->get(c->request, "order"))) return read_order(c, source);
    CTV request = c->object(c), keys = c->array(c);
    c->append(c, keys, c->get(values, "pick"));
    c->put(c, request, "keys", keys);
    CTV sample = c->read(c, source, request);
    if (!sample || !c->number(c->get(c->request, "includeOrder"))) return sample;
    CTV order = read_order(c, source);
    if (!order) return NULL;
    CTV result = c->clone(c, sample);
    c->put(c, result, "keys", c->get(order, "keys"));
    return result;
}
