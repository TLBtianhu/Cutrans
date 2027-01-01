#include "Workspace.h"

static void tab(CT *c, CTV row, const char *key, const char *title, int selected) {
    CTV b = ct_add(c, row, ct_link(c, key, title, key));
    c->put(c, b, "selected", c->boolean(c, selected));
}

static void command(CT *c, CTV row, const char *op, const char *title) {
    CTV button = ct_add(c, row, ct_ui(c, "button"));
    ct_ui_text(c, button, "text", title);
    ct_ui_text(c, button, "key", op);
    CTV action = c->object(c);
    ct_ui_text(c, action, "op", op);
    c->put(c, action, "args", c->object(c));
    c->put(c, button, "command", action);
}

CTV ct_service(CT *c, CTV input) {
    const char *route = c->text(c->get(input, "route"));
    int text = route && !strcmp(route, "carry/code");
    int narrow = c->number(c->get(input, "width")) < 890;
    int active = c->number(c->get(input, "id")) > 0;

    CTV root = ct_ui(c, "column");
    CTV toolbar = ct_add(c, root, ct_ui(c, "row"));
    c->put(c, toolbar, "chrome", c->boolean(c, 1));
    ct_ui_number(c, toolbar, "height", 46);
    ct_ui_number(c, toolbar, "padding", 7);
    ct_ui_number(c, toolbar, "gap", 6);
    ct_add(c, toolbar, ct_label(c, "夜渡"));
    tab(c, toolbar, "carry/compose", "调色", !text);
    tab(c, toolbar, "carry/code", "CUT", text);
    ct_add(c, toolbar, ct_ui(c, "spacer"));
    command(c, toolbar, "undo", "撤销");
    command(c, toolbar, "redo", "重做");

    CTV body = ct_add(c, root, ct_ui(c, "row"));
    ct_ui_number(c, ct_add(c, body, ct_ui(c, "outline")), "width", 200);
    if (!active) {
        ct_add(c, body, ct_ui(c, "empty"));
    } else {
        CTV desk = ct_add(c, body, ct_ui(c, narrow ? "column" : "row"));
        ct_add(c, desk, ct_ui(c, "monitor"));
        CTV properties = ct_add(c, desk, ct_ui(c, text ? "sourceText" : "properties"));
        ct_ui_number(c, properties, narrow ? "height" : "width", narrow ? 225 : 335);
        ct_add(c, root, ct_ui(c, "transport"));
    }
    return ct_root(c, root, text ? "carry/code" : "carry/compose");
}
