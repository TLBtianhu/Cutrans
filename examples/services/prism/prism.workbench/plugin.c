#include "Workspace.h"
// This is a desktop presentation service. It neither writes logic nor handles gestures.
static void text(CT *c, CTV o, const char *key, const char *value) {
    c->put(c, o, key, c->str(c, value));
}

static void link_to(CT *c, CTV bar, const char *route, const char *id, const char *key,
                    const char *title, const char *icon) {
    CTV button = ct_add(c, bar, ct_link(c, key, title, id));
    text(c, button, "icon", icon);
    c->put(c, button, "selected", c->boolean(c, !strcmp(route, id)));
}

static CTV desk(CT *c, CTV input) {
    int compact = c->number(c->get(input, "width")) < 900;
    const char *route = c->text(c->get(input, "route"));
    if (!route || (!strcmp(route, "")) ||
        (compact && (!strcmp(route, "organize") || !strcmp(route, "tasks"))))
        route = "inspector";
    CTV root = ct_ui(c, "row");
    ct_ui_number(c, ct_add(c, root, ct_ui(c, "outline")), "width", compact ? 196 : 230);
    CTV body = ct_add(c, root, ct_ui(c, "column"));
    CTV bar = ct_add(c, body, ct_ui(c, "row"));
    ct_ui_number(c, bar, "height", 46);
    ct_ui_number(c, bar, "gap", 6);
    ct_add(c, bar, ct_label(c, compact ? "棱镜" : "棱镜 · 灯位校准"));
    link_to(c, bar, route, "inspector", "tab/inspector", "校准", "slider.horizontal.3");
    link_to(c, bar, route, "stage", "tab/stage", "监看", "rectangle.on.rectangle");
    link_to(c, bar, route, "cut", "tab/cut", "读数", "number");
    if (!compact) {
        link_to(c, bar, route, "organize", "tab/organize", "编组", "square.grid.2x2");
        link_to(c, bar, route, "tasks", "tab/tasks", "任务", "clock");
    }
    const char *tool = !strcmp(route, "organize") ? "collection" :
                       !strcmp(route, "tasks") ? "jobList" :
                       !c->number(c->get(input, "id")) ? "empty" :
                       !strcmp(route, "stage") ? "monitor" :
                       !strcmp(route, "cut") ? "sourceText" : "properties";
    ct_add(c, body, ct_ui(c, tool));
    CTV result = ct_root(c, root, route);
    text(c, result, "openRoute", "inspector");
    text(c, result, "editRoute", "inspector");
    return result;
}

static CTV inspector(CT *c, CTV input) {
    CTV result = c->object(c);
    const char *plugin = c->text(c->get(input, "plugin"));
    if (!plugin || strcmp(plugin, "demo.dial") != 0) {
        c->put(c, result, "layout", c->get(input, "ui"));
        return result;
    }

    CTV group = c->object(c), children = c->array(c);
    text(c, group, "kind", "group");
    text(c, group, "title", "灯位 · 点「移动刻度」回到中线");
    CTV surface = c->object(c);
    text(c, surface, "kind", "canvas");
    text(c, surface, "editor", "demo.dial/main");
    c->put(c, surface, "height", c->num(c, 152));
    c->append(c, children, surface);
    CTV field = c->object(c);
    text(c, field, "kind", "field");
    text(c, field, "path", "/amount");
    text(c, field, "control", "number");
    c->append(c, children, field);
    CTV reset = c->object(c), args = c->object(c);
    text(c, reset, "kind", "action");
    text(c, reset, "name", "set");
    c->put(c, args, "value", c->num(c, 0.5));
    c->put(c, reset, "args", args);
    c->append(c, children, reset);
    c->put(c, group, "children", children);
    c->put(c, result, "layout", group);
    return result;
}

// Preserve aspect ratio and leave room for controls on the right and below.
// The host adds the window origin and snaps the four values to device pixels.
static CTV framing(CT *c, CTV input) {
    double w = c->number(c->get(input, "width"));
    double h = c->number(c->get(input, "height"));
    double a = c->number(c->get(input, "aspect"));
    if (!(w > 0 && h > 0 && a > 0)) return c->fail(c, "取景需要正宽高和比例");
    double width = 0.90 * w, height = 0.84 * h;
    if (width > height * a) width = height * a;
    else height = width / a;
    CTV r = c->object(c);
    c->put(c, r, "x", c->num(c, (w - width) * 0.24));
    c->put(c, r, "y", c->num(c, (h - height) * 0.22));
    c->put(c, r, "width", c->num(c, width));
    c->put(c, r, "height", c->num(c, height));
    return r;
}

CTV ct_service(CT *c, CTV input) {
    const char *name = c->text(c->get(c->request, "service"));
    if (name && strcmp(name, "gui") == 0) return desk(c, input);
    if (name && strcmp(name, "schema") == 0) return inspector(c, input);
    if (name && strcmp(name, "canvas") == 0) return framing(c, input);
    return c->fail(c, "未知服务");
}
