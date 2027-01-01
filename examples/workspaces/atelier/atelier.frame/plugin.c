#include "Workspace.h"

// A dedicated, single-print window. The named surface can also be retargeted
// from a connected client without rebuilding the print or changing its data.
CTV ct_service(CT *c, CTV input) {
    double w = c->number(c->get(input, "width"));
    double h = c->number(c->get(input, "height"));
    CTV paper = ct_ui(c, "surface");
    ct_ui_text(c, paper, "key", "press");
    ct_ui_text(c, paper, "observer", "atelier");
    ct_ui_text(c, paper, "viewId", "print");
    ct_ui_text(c, paper, "editor", "atelier.print/press");
    if (w > 0 && h > 0) ct_ui_number(c, paper, "aspect", w / h);
    CTV result = ct_root(c, paper, "print");
    c->put(c, result, "chrome", c->boolean(c, 0));
    return result;
}
