#include "Cutrans.h"

// Diagnostic only. The complete layout for the SDK's demo.dial consists of one canvas.
CTV ct_service(CT *c, CTV input) {
    CTV result = c->object(c), n = c->object(c);
    if (!result || !n) return NULL;
    c->put(c, n, "kind", c->str(c, "canvas"));
    c->put(c, n, "editor", c->str(c, "demo.dial/main"));
    c->put(c, n, "height", c->num(c, 160));
    c->put(c, result, "layout", n);
    return result;
}
