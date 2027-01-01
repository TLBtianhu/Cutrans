#include "Workspace.h"

static void field(CT *c, CTV parent, const char *path, const char *control) {
    CTV item = ct_add(c, parent, ct_ui(c, "field"));
    ct_ui_text(c, item, "path", path);
    ct_ui_text(c, item, "control", control);
}

CTV ct_service(CT *c, CTV input) {
    CTV out = c->object(c);
    double w = c->number(c->get(input, "width"));
    ct_ui_number(c, out, "segments", w >= 420 ? 4 : 2);
    ct_ui_text(c, out, "bounded", w >= 420 ? "slider" : "number");
    const char *target = c->text(c->get(input, "plugin"));
    if (!target || strcmp(target, "ridge.postcard")) {
        // Preserve other authors' layouts, including an explicit null for auto.
        c->put(c, out, "layout", c->get(input, "ui"));
        return out;
    }
    CTV form = ct_ui(c, "column");
    CTV sun = ct_add(c, form, ct_ui(c, "group"));
    ct_ui_text(c, sun, "title", "日轮位置");
    CTV pair = w >= 520 ? ct_add(c, sun, ct_ui(c, "row")) : sun;
    field(c, pair, "/east", "number");
    field(c, pair, "/altitude", "number");
    CTV sky = ct_add(c, form, ct_ui(c, "group"));
    ct_ui_text(c, sky, "title", "天空");
    field(c, sky, "/time", "segments");
    field(c, sky, "/radius", "slider");
    c->put(c, out, "layout", form);
    return out;
}
