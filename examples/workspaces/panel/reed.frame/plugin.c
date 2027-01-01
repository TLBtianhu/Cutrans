#include "Workspace.h"

// Fit first, then inset one sixteenth of the fitted image on all sides.
CTV ct_service(CT *c, CTV input) {
    double w = c->number(c->get(input, "width"));
    double h = c->number(c->get(input, "height"));
    double aspect = c->number(c->get(input, "aspect"));
    if (!(w > 0 && h > 0 && aspect > 0))
        return c->fail(c, "取景宽、高、宽高比须为正数");
    double width = 0.875 * (w < h * aspect ? w : h * aspect);
    double height = width / aspect;
    CTV result = c->object(c);
    ct_ui_number(c, result, "x", (w - width) / 2);
    ct_ui_number(c, result, "y", (h - height) / 2);
    ct_ui_number(c, result, "width", width);
    ct_ui_number(c, result, "height", height);
    return result;
}
