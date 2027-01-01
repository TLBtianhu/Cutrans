#include "Cutrans.h"
#include <stdio.h>

static int has_type(CT *c, CTV field, const char *type) {
    const char *s = c->text(c->get(field, "type"));
    return s && !strcmp(s, type);
}

static CTV node(CT *c, const char *kind, const char *path) {
    CTV n = c->object(c);
    if (!n) return NULL;
    c->put(c, n, "kind", c->str(c, kind));
    if (path) c->put(c, n, "path", c->str(c, path));
    return n;
}

// Only replace the automatic form when every author field can be represented.
// Existing layouts, nested arrays and action forms are left to the author.
CTV ct_service(CT *c, CTV input) {
    CTV out = c->object(c);
    if (!out) return NULL;
    CTV ui = c->get(input, "ui");
    c->put(c, out, "layout", ui);
    if (c->kind(ui) == CT_OBJECT || c->count(c->get(input, "actions"))) return out;

    CTV fields = c->get(c->get(input, "schema"), "fields");
    if (c->kind(fields) != CT_OBJECT || c->count(fields) != 1) return out;
    const char *name = c->key(fields, 0);
    if (!name) return out;
    CTV list = c->get(fields, name);
    if (!has_type(c, list, "array") || !c->number(c->get(list, "identity"))) return out;
    CTV properties = c->get(c->get(list, "items"), "fields");
    if (c->kind(properties) != CT_OBJECT || !c->count(properties)) return out;
    int numbers = 0;
    for (size_t i = 0; i < c->count(properties); i++) {
        const char *key = c->key(properties, i);
        if (!key || strlen(name) + strlen(key) > 500) return out;
        CTV field = c->get(properties, key);
        if (has_type(c, field, "integer") || has_type(c, field, "number")) numbers++;
        else if (!has_type(c, field, "boolean") && !has_type(c, field, "string")) return out;
    }
    if (!numbers) return out;

    const char *plugin = c->text(c->get(input, "plugin"));
    CTV editors = c->get(input, "editors");
    const char *picked = NULL;
    for (size_t i = 0; plugin && c->kind(editors) == CT_OBJECT && i < c->count(editors); i++) {
        const char *key = c->key(editors, i);
        if (!key) continue;
        CTV ed = c->get(editors, key);
        const char *target = c->text(c->get(ed, "target"));
        if (!target || strcmp(target, plugin)) continue;
        if (!picked) picked = key;
        if (c->number(c->get(ed, "primary"))) {
            picked = key;
            break;
        }
    }

    CTV column = node(c, "column", NULL), children = c->array(c);
    if (!column || !children) return NULL;
    char path[512];
    if (picked) {
        if (strlen(plugin) + strlen(picked) > 500) return out;
        snprintf(path, sizeof path, "%s/%s", plugin, picked);
        CTV surface = node(c, "canvas", NULL);
        if (!surface) return NULL;
        c->put(c, surface, "editor", c->str(c, path));
        double height = 112 + 20 * (numbers > 4 ? 4 : numbers);
        c->put(c, surface, "height", c->num(c, height));
        c->append(c, children, surface);
    }
    snprintf(path, sizeof path, "/%s", name);
    CTV rows = node(c, "list", path);
    if (!rows) return NULL;
    c->append(c, children, rows);
    for (size_t i = 0; i < c->count(properties); i++) {
        const char *key = c->key(properties, i);
        if (!key) return NULL;
        snprintf(path, sizeof path, "/%s/@/%s", name, key);
        CTV item = node(c, "field", path);
        if (!item) return NULL;
        CTV field = c->get(properties, key);
        if (has_type(c, field, "integer") || has_type(c, field, "number")) {
            int slide = has_type(c, field, "number") && c->get(field, "min") && c->get(field, "max");
            c->put(c, item, "control", c->str(c, slide ? "slider" : "number"));
        }
        c->append(c, children, item);
    }
    c->put(c, column, "children", children);
    c->put(c, out, "layout", column);
    return out;
}
