#include "Cutrans.h"

// The two plugins address the same slice through different field names.
static CTV selection(CT *c, int local) {
    CTV query = c->object(c), keys = c->array(c);
    const char *names[] = {"unknown", "edge", "deep", "high", "low"};
    for (size_t i = 0; i < sizeof(names)/sizeof(*names); ++i)
        c->append(c, keys, c->str(c, names[i]));
    c->put(c, query, "keys", keys);
    c->put(c, query, "parent", c->str(c, "ridge"));
    if (local) c->put(c, query, "parentField", c->str(c, "group"));
    c->put(c, query, "field", c->str(c, local ? "metres" : "height"));
    c->put(c, query, "from", c->num(c, 10));
    c->put(c, query, "until", c->num(c, 20));
    return query;
}
