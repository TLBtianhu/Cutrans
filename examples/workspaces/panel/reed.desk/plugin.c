#include "Workspace.h"

static void page(CT *c, CTV bar, const char *id, const char *text, const char *route, int active) {
    CTV b = ct_add(c, bar, ct_link(c, id, text, route));
    c->put(c, b, "selected", c->boolean(c, active));
}

static void history(CT *c, CTV bar, const char *id, const char *text, const char *op) {
    CTV b = ct_add(c, bar, ct_ui(c, "button"));
    ct_ui_text(c, b, "text", text);
    ct_ui_text(c, b, "key", id);
    CTV cmd = c->object(c);
    ct_ui_text(c, cmd, "op", op);
    c->put(c, cmd, "args", c->object(c));
    c->put(c, b, "command", cmd);
}

CTV ct_service(CT *c, CTV input) {
    const char *route = c->text(c->get(input, "route"));
    int browse = route && !strcmp(route, "index");
    int cut = route && !strcmp(route, "cut");
    int narrow = c->number(c->get(input, "width")) < 850;
    int empty = c->number(c->get(input, "id")) == 0;
    CTV root = ct_ui(c, "column");
    CTV bar = ct_add(c, root, ct_ui(c, "row"));
    ct_ui_number(c, bar, "padding", 8);
    ct_ui_number(c, bar, "gap", 6);
    ct_ui_number(c, bar, "height", 48);
    c->put(c, bar, "chrome", c->boolean(c, 1));
    if (!narrow) ct_add(c, bar, ct_label(c, "苇岸  /  校样台"));
    page(c, bar, "reed/index", "合成", "index", browse);
    page(c, bar, "reed/desk", "校样", "desk", !browse && !cut);
    page(c, bar, "reed/cut", "CUT", "cut", cut);
    ct_add(c, bar, ct_ui(c, "spacer"));
    history(c, bar, "reed/undo", "撤销", "undo");
    history(c, bar, "reed/redo", "重做", "redo");

    if (browse || empty) {
        CTV body = ct_add(c, root, ct_ui(c, "row"));
        ct_ui_number(c, ct_add(c, body, ct_ui(c, "outline")), "width", narrow ? 218 : 290);
        ct_add(c, body, ct_ui(c, empty ? "empty" : "properties"));
    } else if (cut) {
        ct_add(c, root, ct_ui(c, "sourceText"));
    } else {
        CTV body = ct_add(c, root, ct_ui(c, narrow ? "column" : "row"));
        ct_add(c, body, ct_ui(c, "monitor"));
        CTV panel = ct_add(c, body, ct_ui(c, "properties"));
        ct_ui_number(c, panel, narrow ? "height" : "width", narrow ? 280 : 320);
    }
    CTV result = ct_root(c, root, browse ? "index" : cut ? "cut" : "desk");
    ct_ui_text(c, result, "openRoute", "desk");
    ct_ui_text(c, result, "editRoute", "desk");
    c->put(c, result, "chrome", c->boolean(c, 0));
    c->put(c, result, "spacebar", c->boolean(c, 1));
    return result;
}
