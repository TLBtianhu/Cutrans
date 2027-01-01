#include "Cutrans.h"

// Keep explicit layouts intact. Without a ui, let the built-in form handle every field.
CTV ct_service(CT *c, CTV input) {
    CTV output = c->object(c);
    if (!output) return NULL;
    c->put(c, output, "layout", c->get(input, "ui"));
    c->put(c, output, "bounded", c->str(c, "number"));
    c->put(c, output, "segments", c->num(c, 0));
    return output;
}
