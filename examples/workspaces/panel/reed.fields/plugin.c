#include "Workspace.h"

CTV ct_service(CT *c, CTV input) {
    CTV result = c->object(c);
    const char *plugin = c->text(c->get(input, "plugin"));
    double width = c->number(c->get(input, "width"));
    ct_ui_text(c, result, "bounded", width >= 300 ? "slider" : "number");
    ct_ui_number(c, result, "segments", width >= 300 ? 4 : 2);
    if (!plugin || strcmp(plugin, "demo.dial")) {
        c->put(c, result, "layout", c->get(input, "ui"));
        return result;
    }

    CTV group = ct_ui(c, "group");
    ct_ui_text(c, group, "title", "刻度校准");
    CTV field = ct_add(c, group, ct_ui(c, "field"));
    ct_ui_text(c, field, "path", "/amount");
    ct_ui_text(c, field, "control", "number");
    CTV action = ct_add(c, group, ct_ui(c, "action"));
    ct_ui_text(c, action, "name", "set");
    CTV args = c->object(c);
    ct_ui_number(c, args, "value", 0.5);
    c->put(c, action, "args", args);
    c->put(c, result, "layout", group);
    return result;
}
