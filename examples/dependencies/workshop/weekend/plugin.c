#include "Cutrans.h"

CTV ct_render(CT *c, CTV values) {
    CTV report = c->object(c);
    if (!report) return NULL;
    double seats = 0;
    const char *days[] = {"sat", "sun"};
    for (size_t i = 0; i < 2; ++i) {
        uint64_t ref = (uint64_t)c->number(c->get(values, days[i]));
        CTV day = c->read(c, ref, NULL);
        if (!day) return NULL;
        CTV count = c->get(day, "seats");
        if (c->kind(count) != CT_NUMBER) return c->fail(c, "班额投影缺少总人数");
        c->put(c, report, days[i], count);
        seats += c->number(count);
    }
    c->put(c, report, "seats", c->num(c, seats));
    return report;
}
