#include "Cutrans.h"
#include <string.h>
static double value(CT *c, CTV v) { return c->number(c->get(v, "value")); }
static double part(CT *c, CTV v, const char *key) {
    double id = c->number(c->get(v, key));
    return id ? value(c, c->read(c, (uint64_t)id, NULL)) : 0;
}
CTV ct_render(CT *c, CTV v) {
    CTV out = c->object(c), kept = c->get(c->state, "kept");
    c->put(c, out, "cold", c->boolean(c, !kept));
    if (!kept) {
        kept = c->num(c, part(c, v, "a") * 5 + part(c, v, "b") * 7 + c->number(c->get(v, "add")));
        /* Loose ones keep nothing, and may start or stop doing so. */
        if (!c->number(c->get(v, "loose"))) c->put(c, c->state, "kept", kept);
    }
    c->put(c, out, "value", kept);
    return out;
}
CTV ct_play(CT *c, CTV p) {
    CTV out = c->object(c), kept = c->get(c->state, "shown");
    if (!kept) { kept = c->num(c, -value(c, p)); c->put(c, c->state, "shown", kept); }
    c->put(c, out, "value", kept);
    return out;
}
CTV ct_draw(CT *c, CTV v, CTV view) {
    void *raw; int w = c->number(c->get(c->request, "width")), h = c->number(c->get(c->request, "height"));
    CTV out = c->buffer(c, (size_t)w * h * 4, &raw);
    double shown = value(c, c->preview(c));
    if (out && w * h * 4 >= (int)sizeof shown) memcpy(raw, &shown, sizeof shown);
    return out;
}
CTV ct_interact(CT *c, CTV v, CTV view, CTV event, CTV gesture) {
    CTV reply = c->object(c), next = c->clone(c, v);
    c->put(c, next, "add", c->num(c, c->number(c->get(event, "x"))));
    c->put(c, reply, "values", next);
    return reply;
}
