#include "Workspace.h"

CTV ct_service(CT *c, CTV input) {
    CTV page = ct_ui(c, "surface");
    ct_ui_text(c, page, "key", "harbour");
    ct_ui_text(c, page, "observer", "tide");
    ct_ui_text(c, page, "viewId", "paper");
    ct_ui_text(c, page, "editor", "tide.paper/place");
    ct_ui_number(c, page, "aspect", 1.6);
    CTV result = ct_root(c, page, "harbour");
    c->put(c, result, "chrome", c->boolean(c, 0));
    return result;
}
