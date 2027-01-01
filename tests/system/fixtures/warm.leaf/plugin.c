#include "Cutrans.h"
/* Trusts its state completely. Any stale state becomes a wrong number. */
CTV ct_render(CT *c, CTV v) {
    CTV out = c->object(c), kept = c->get(c->state, "kept");
    c->put(c, out, "cold", c->boolean(c, !kept));
    if (!kept) {
        double sum = 2 * c->number(c->get(v, "n"));
        CTV rows = c->get(v, "rows");
        for (size_t i = 0; i < c->count(rows); i++) sum += (double)(i + 1) * c->number(c->get(c->at(rows, i), "k"));
        kept = c->num(c, sum);
        c->put(c, c->state, "kept", kept);
    }
    c->put(c, out, "value", kept);
    return out;
}
