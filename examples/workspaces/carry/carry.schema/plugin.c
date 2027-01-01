#include "Workspace.h"

// Group flat schemas without assuming a particular business package.
// A declared custom UI, nested structures and action forms retain their normal layout.
static CTV compact_group(CT *c, CTV input, int compact) {
    CTV original = c->get(input, "ui");
    CTV fields = c->get(c->get(input, "schema"), "fields");
    if (c->kind(original) == CT_OBJECT || c->count(c->get(input, "actions")) ||
        !c->count(fields) || c->count(fields) > 8) return original;
    CTV group = ct_ui(c, "group");
    ct_ui_text(c, group, "title", "常用参数");
    for (size_t i = 0; i < c->count(fields); ++i) {
        const char *key = c->key(fields, i);
        char path[256] = "/";
        if (!key || strlen(key) >= sizeof(path)-1) return original;
        const char *type = c->text(c->get(c->get(fields, key), "type"));
        if (!type || !strcmp(type, "array") || !strcmp(type, "object")) return original;
        memcpy(path + 1, key, strlen(key) + 1);
        CTV row = ct_add(c, group, ct_ui(c, "field"));
        ct_ui_text(c, row, "path", path);
        if (compact && (!strcmp(type, "number") || !strcmp(type, "integer")))
            ct_ui_text(c, row, "control", "number");
    }
    return group;
}

CTV ct_service(CT *c, CTV input) {
    CTV out = c->object(c);
    int compact = c->number(c->get(input, "width")) < 280;
    ct_ui_text(c, out, "bounded", compact ? "number" : "slider");
    ct_ui_number(c, out, "segments", compact ? 0 : 3);
    c->put(c, out, "layout", compact_group(c, input, compact));
    return out;
}
