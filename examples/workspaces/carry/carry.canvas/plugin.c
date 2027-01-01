#include "Workspace.h"

CTV ct_service(CT *c, CTV input) {
    double w = c->number(c->get(input, "width"));
    double h = c->number(c->get(input, "height"));
    double aspect = c->number(c->get(input, "aspect"));
    if (!(w > 0 && h > 0 && aspect > 0)) return c->fail(c, "invalid bounds");
    double width = (w / h > aspect ? h * aspect : w) * 0.92;
    double height = width / aspect;
    CTV box = c->object(c);
    ct_ui_number(c, box, "x", (w - width) / 2);
    ct_ui_number(c, box, "y", (h - height) / 2);
    ct_ui_number(c, box, "width", width);
    ct_ui_number(c, box, "height", height);
    return box;
}
