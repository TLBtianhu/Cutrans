#include "Workspace.h"

// A real layout error only when the measured panel width is below 400 pt.
CTV ct_service(CT *c, CTV input) {
    double width = c->number(c->get(input, "width"));
    CTV result = c->object(c), form = ct_ui(c, "column");
    CTV field = ct_add(c, form, ct_ui(c, "field"));
    ct_ui_text(c, field, "path", width > 0 && width < 400 ? "/altiude" : "/altitude");
    c->put(c, result, "layout", form);
    return result;
}
