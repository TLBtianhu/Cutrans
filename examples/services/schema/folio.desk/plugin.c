#include "Workspace.h"

// Route keys and the choice of controls belong to this proofing desk.
CTV ct_service(CT *c, CTV input) {
    static const struct { const char *id, *key, *label, *short_label, *kind; } tools[] = {
        {"inspector", "tab/inspector", "参数校对", "参数", "properties"},
        {"cut", "tab/cut", "逻辑原文", "原文", "sourceText"},
        {"stage", "tab/stage", "效果预览", "预览", "monitor"},
        {"organize", "tab/organize", "整理合成", "整理", "collection"},
        {"tasks", "tab/tasks", "任务进度", "任务", "jobList"},
    };
    const size_t count = sizeof tools / sizeof *tools;
    const char *route = c->text(c->get(input, "route"));
    const int compact = c->number(c->get(input, "width")) < 960;
    size_t active = 0;
    for (size_t i = 0; route && i < count; ++i) {
        if (!strcmp(route, tools[i].id)) active = i;
    }

    CTV root = ct_ui(c, "row");
    ct_ui_number(c, ct_add(c, root, ct_ui(c, "outline")), "width", compact ? 202 : 236);
    CTV main = ct_add(c, root, ct_ui(c, "column"));
    CTV bar = ct_add(c, main, ct_ui(c, "row"));
    ct_ui_number(c, bar, "height", 44);
    ct_ui_number(c, bar, "gap", 5);
    for (size_t i = 0; i < count; ++i) {
        CTV button = ct_add(c, bar, ct_link(c, tools[i].key,
                           compact ? tools[i].short_label : tools[i].label, tools[i].id));
        c->put(c, button, "selected", c->boolean(c, i == active));
    }
    int no_target = active < 3 && !c->number(c->get(input, "id"));
    ct_add(c, main, ct_ui(c, no_target ? "empty" : tools[active].kind));
    CTV result = ct_root(c, root, tools[active].id);
    ct_ui_text(c, result, "openRoute", "inspector");
    ct_ui_text(c, result, "editRoute", "inspector");
    return result;
}
