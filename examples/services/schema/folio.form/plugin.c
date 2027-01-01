#include "Cutrans.h"
#include <stdio.h>

static int is(CT *c, CTV object, const char *key, const char *expected) {
    const char *actual = c->text(c->get(object, key));
    return actual && expected && !strcmp(actual, expected);
}

static CTV node(CT *c, const char *kind) {
    CTV n = c->object(c);
    if (n) c->put(c, n, "kind", c->str(c, kind));
    return n;
}

static CTV container(CT *c, const char *kind, const char *title, CTV children) {
    CTV n = node(c, kind);
    if (!n || !children) return NULL;
    if (title) c->put(c, n, "title", c->str(c, title));
    c->put(c, n, "children", children);
    return n;
}

static CTV binding(CT *c, const char *kind, const char *prefix, const char *key) {
    char path[512];
    int len = snprintf(path, sizeof path, "%s/%s", prefix, key);
    if (len < 0 || len >= (int)sizeof path) return NULL;
    CTV n = node(c, kind);
    if (n) c->put(c, n, "path", c->str(c, path));
    return n;
}

static int scalar(CT *c, CTV field) {
    return is(c, field, "type", "string") || is(c, field, "type", "boolean") ||
           is(c, field, "type", "integer") || is(c, field, "type", "number");
}

static int numeric(CT *c, CTV field) {
    return is(c, field, "type", "integer") || is(c, field, "type", "number");
}

static CTV control(CT *c, CTV fields, const char *prefix, const char *key) {
    CTV field = c->get(fields, key), n = binding(c, "field", prefix, key);
    if (!n) return NULL;
    const char *style = NULL;
    if (numeric(c, field)) {
        CTV lo = c->get(field, "min"), hi = c->get(field, "max");
        double span = c->number(hi) - c->number(lo);
        int coarse = is(c, field, "type", "integer") && span > 100;
        style = lo && hi && span > 0 && !coarse ? "slider" : "number";
    } else if (is(c, field, "type", "boolean")) style = "toggle";
    else if (c->get(field, "enum")) style = c->count(c->get(field, "enum")) == 2 ? "segments" : "menu";
    if (style) c->put(c, n, "control", c->str(c, style));
    return n;
}

// Keep adjacent integer entry boxes on the same line. Never pair text boxes or sliders.
static int add_fields(CT *c, CTV children, CTV fields, const char *prefix, const char *skip, int pair_numbers) {
    CTV pending = NULL;
    for (size_t i = 0; i < c->count(fields); ++i) {
        const char *key = c->key(fields, i);
        if (!key) return 0;
        if (skip && !strcmp(skip, key)) continue;
        CTV field = control(c, fields, prefix, key);
        if (!field) return 0;
        if (pair_numbers && is(c, field, "control", "number") && is(c, c->get(fields, key), "type", "integer")) {
            if (!pending) {
                pending = field;
                continue;
            }
            CTV pair = c->array(c);
            if (!pair) return 0;
            c->append(c, pair, pending);
            c->append(c, pair, field);
            field = container(c, "row", NULL, pair);
            if (!field) return 0;
        } else if (pending) c->append(c, children, pending);
        c->append(c, children, field);
        pending = NULL;
    }
    if (pending) c->append(c, children, pending);
    return 1;
}

#ifndef FOLIO_FIELDS_ONLY
static int editor_preview(CT *c, CTV children, CTV input) {
    CTV editors = c->get(input, "editors");
    if (c->count(editors) != 1) return 1;
    const char *key = c->key(editors, 0), *plugin = c->text(c->get(input, "plugin"));
    if (!key || !plugin) return 1;
    CTV ed = c->get(editors, key);
    if (!is(c, ed, "target", plugin) || !is(c, ed, "as", "image") ||
        c->number(c->get(ed, "embeddedOnly"))) return 1;
    char id[362];
    int len = snprintf(id, sizeof id, "%s/%s", plugin, key);
    if (len < 0 || len >= (int)sizeof id) return 0;
    CTV preview = node(c, "canvas");
    if (!preview) return 0;
    c->put(c, preview, "editor", c->str(c, id));
    c->put(c, preview, "height", c->num(c, 152));
    c->append(c, children, preview);
    return 1;
}
#endif

// A small form has scalar defaults, at most one flat identity list and a few actions.
// Fall back as a whole if any field needs the full inspector.
static CTV compact_layout(CT *c, CTV input) {
    const int pair_numbers = c->number(c->get(input,"width")) >= 700;
    CTV fields = c->get(c->get(input, "schema"), "fields");
    CTV actions = c->get(input, "actions");
    if (!c->count(fields) || c->count(fields) > 12 || c->count(actions) > 4) return NULL;
    const char *list = NULL;
    CTV rows = NULL, details = NULL;
    for (size_t i = 0; i < c->count(fields); ++i) {
        const char *key = c->key(fields, i);
        if (!key) return NULL;
        CTV field = c->get(fields, key);
        if (scalar(c, field)) continue;
        if (list || !is(c, field, "type", "array") || !c->number(c->get(field, "identity"))) return NULL;
        list = key;
        rows = field;
        details = c->get(c->get(rows, "items"), "fields");
        if (!c->count(details) || c->count(details) > 8) return NULL;
        for (size_t j = 0; j < c->count(details); ++j) {
            const char *k = c->key(details, j);
            if (!k || !scalar(c, c->get(details, k))) return NULL;
        }
    }
    CTV children = c->array(c);
    if (!children) return NULL;
#ifndef FOLIO_FIELDS_ONLY
    if (!list && c->count(fields) <= 4 && !editor_preview(c, children, input)) return NULL;
#endif
    if (c->count(fields) > (list != NULL)) {
        CTV params = c->array(c);
        if (!params || !add_fields(c, params, fields, "", list, pair_numbers)) return NULL;
        CTV section = container(c, "group", list ? "整体设置" : "参数", params);
        if (!section) return NULL;
        c->append(c, children, section);
    }
    if (list) {
        CTV select = binding(c, "list", "", list), params = c->array(c);
        if (!select || !params) return NULL;
        c->append(c, children, select);
        char prefix[512];
        int len = snprintf(prefix, sizeof prefix, "/%s/@", list);
        if (len < 0 || len >= (int)sizeof prefix) return NULL;
        const char *label = c->text(c->get(rows, "label"));
        if (label) {
            if (!c->get(details, label)) return NULL;
            CTV first = control(c, details, prefix, label);
            if (!first) return NULL;
            c->append(c, params, first);
        }
        if (!add_fields(c, params, details, prefix, label, pair_numbers)) return NULL;
        CTV section = container(c, "group", "所选项目", params);
        if (!section) return NULL;
        c->append(c, children, section);
    }
    for (size_t i = 0; i < c->count(actions); ++i) {
        const char *key = c->key(actions, i);
        CTV action = node(c, "action");
        if (!key || !action) return NULL;
        c->put(c, action, "name", c->str(c, key));
        c->append(c, children, action);
    }
    return container(c, "column", NULL, children);
}

CTV ct_service(CT *c, CTV input) {
    CTV output = c->object(c), ui = c->get(input, "ui");
    if (!output) return NULL;
    CTV layout = c->kind(ui) == CT_OBJECT ? ui : compact_layout(c, input);
    c->put(c, output, "layout", layout ? layout : ui);
    c->put(c, output, "bounded", c->str(c, "slider"));
    c->put(c, output, "segments", c->num(c, 2));
    return output;
}
