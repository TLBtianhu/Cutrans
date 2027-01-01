#include "Workspace.h"
#include <stdio.h>

static void tab(CT *c, CTV bar, const char *key, const char *title, const char *route) {
    CTV link = ct_add(c, bar, ct_link(c, key, title, key));
    c->put(c, link, "selected", c->boolean(c, !strcmp(key, route)));
}

static void history(CT *c, CTV bar, const char *key, const char *title, const char *op) {
    CTV button = ct_add(c, bar, ct_ui(c, "button"));
    ct_ui_text(c, button, "key", key);
    ct_ui_text(c, button, "text", title);
    CTV command = c->object(c);
    ct_ui_text(c, command, "op", op);
    c->put(c, command, "args", c->object(c));
    c->put(c, button, "command", command);
}

CTV ct_service(CT *c, CTV input) {
    double w = c->number(c->get(input, "width"));
    double h = c->number(c->get(input, "height"));
    double id = c->number(c->get(input, "id"));
    const char *route = c->text(c->get(input, "route"));
    if (!id) route = "shelf";
    else if (!route || !*route) route = "print";

    CTV root = ct_ui(c, "column");
    CTV bar = ct_add(c, root, ct_ui(c, "row"));
    ct_ui_number(c, bar, "height", 50);
    ct_ui_number(c, bar, "padding", 8);
    ct_ui_number(c, bar, "gap", 6);
    c->put(c, bar, "chrome", c->boolean(c, 1));
    if (w >= 660) ct_add(c, bar, ct_label(c, "山房    /    印样室      "));
    tab(c, bar, "shelf", "作品", route);
    if (id) {
        tab(c, bar, "print", "调校", route);
        tab(c, bar, "proof", "全图", route);
        tab(c, bar, "source", "CUT", route);
        ct_add(c, bar, ct_ui(c, "spacer"));
        history(c, bar, "backstep", "撤销", "undo");
        history(c, bar, "forwardstep", "重做", "redo");
    }
    if (!strcmp(route, "shelf")) {
        ct_add(c, root, ct_ui(c, "outline"));
    } else if (!strcmp(route, "source")) {
        ct_add(c, root, ct_ui(c, "sourceText"));
    } else {
        int stacked = w < 830 && h >= 460;
        CTV split = ct_add(c, root, ct_ui(c, stacked ? "column" : "row"));
        CTV view = ct_add(c, split, ct_ui(c, "surface"));
        // A named view remembers its first target. Give each print its own view.
        char name[40];
        snprintf(name, sizeof name, "page%.0f", id);
        ct_ui_text(c, view, "key", "paper");
        ct_ui_text(c, view, "observer", "ridge");
        ct_ui_text(c, view, "viewId", name);
        ct_ui_number(c, view, "id", id);
        ct_ui_number(c, view, "aspect", 1.5);
        if (strcmp(route, "proof")) {
            CTV form = ct_add(c, split, ct_ui(c, "properties"));
            if (stacked) ct_ui_number(c, view, "height", h * .40);
            else ct_ui_number(c, form, "width", w < 720 ? w * .54 : 340);
        }
    }
    CTV response = ct_root(c, root, route);
    c->put(c, response, "chrome", c->boolean(c, !strcmp(route, "shelf")));
    ct_ui_text(c, response, "openRoute", "print");
    ct_ui_text(c, response, "editRoute", "print");
    return response;
}
