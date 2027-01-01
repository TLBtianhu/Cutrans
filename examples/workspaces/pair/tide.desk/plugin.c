#include "Workspace.h"

static void add_pane(CT *c, CTV parent, int second) {
    const char *key = second ? "B" : "A";
    CTV pane = ct_add(c, parent, ct_ui(c, "column"));
    ct_ui_number(c, pane, "gap", 6);
    ct_add(c, pane, ct_label(c, second ? "取景 B" : "取景 A"));
    CTV v = ct_add(c, pane, ct_ui(c, "surface"));
    ct_ui_text(c, v, "key", key);
    ct_ui_text(c, v, "observer", "harbour");
    ct_ui_text(c, v, "viewId", key);
    ct_ui_text(c, v, "editor", "tide.scene/arrange");
    ct_ui_number(c, v, "aspect", 1.2);
    CTV position = c->object(c);
    ct_ui_number(c, position, "t", second ? 1.25 : .25);
    ct_ui_text(c, v, "cursor", "t");
    c->put(c, v, "position", position);
}

CTV ct_service(CT *c, CTV input) {
    const char *route = c->text(c->get(input, "route"));
    int swapped = route && !strcmp(route, "BA");
    double width = c->number(c->get(input, "width"));
    double height = c->number(c->get(input, "height"));
    if (!c->number(c->get(input, "id"))) return ct_root(c, ct_ui(c, "outline"), "AB");

    CTV root = ct_ui(c, "column");
    ct_ui_number(c, root, "padding", 16);
    ct_ui_number(c, root, "gap", 12);
    CTV tools = ct_add(c, root, ct_ui(c, "row"));
    ct_ui_number(c, tools, "height", 40);
    ct_ui_number(c, tools, "gap", 14);
    ct_add(c, tools, ct_label(c, "潮汐海报"));
    if (width >= 640)
        ct_add(c, tools, ct_label(c, "拖动天空移动太阳，拖动海面移动帆船"));
    ct_add(c, tools, ct_ui(c, "spacer"));
    ct_add(c, tools, ct_link(c, "swap", "交换位置", swapped ? "AB" : "BA"));
    CTV pair = ct_add(c, root, ct_ui(c, width < height ? "column" : "row"));
    ct_ui_number(c, pair, "gap", 16);
    add_pane(c, pair, swapped);
    add_pane(c, pair, !swapped);
    return ct_root(c, root, swapped ? "BA" : "AB");
}
