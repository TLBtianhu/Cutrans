#include "Canvas.h"

// Public output is the route alone. Selection and magnification belong to a view.
CTV ct_render(CT *c, CTV values) {
    return c->get(values, "marks");
}

typedef struct { CTAxis x, y; } Chart;

static Chart chart(CT *c, CTV view) {
    double k = ct_scale(c);
    double w = c->number(c->get(c->request, "width")) / k;
    double h = c->number(c->get(c->request, "height")) / k;
    double pad = fmin(16, fmin(w, h) / 8);
    double low = c->number(c->get(view, "detail")) ? .25 : 0;
    return (Chart){{low, 1-low, pad, w-pad, 0}, {low, 1-low, pad, h-pad, 0}};
}

static CTPoint position(CT *c, Chart m, CTV row) {
    return (CTPoint){ct_map(m.x, c->number(c->get(row, "x"))),
                     ct_map(m.y, c->number(c->get(row, "y")))};
}

CTV ct_draw(CT *c, CTV values, CTV view) {
    CTCanvas b;
    if (!ct_canvas(c, &b)) return NULL;
    Chart m = chart(c, view);
    CTPoint center = {b.w * .5, b.h * .5};
    CTRect bounds = {0, 0, b.w, b.h};
    ct_panel(&b, bounds, 0, b.ink.lane, 1, 0);
    double dx = ct_map(m.x, .1) - ct_map(m.x, 0);
    double dy = ct_map(m.y, .1) - ct_map(m.y, 0);
    ct_grid(&b, bounds, center, dx, dy);
    ct_ruler(&b, (CTRect){0, 0, b.w, 8}, center.x, dx * .2, 5);
    ct_ruler(&b, (CTRect){0, b.h - 8, b.w, 8}, center.x, dx * .2, 5);
    for (int i = 1; i <= 3; ++i) {
        double r = i * fmin(dx, dy);
        CTRect ring = {center.x-r, center.y-r, 2*r, 2*r};
        ct_panel(&b, ring, r, b.ink.info, .07, 0);
        ct_panel(&b, ring, r, b.ink.info, .44, 1);
    }

    CTV rows = c->get(values, "marks");
    const char *selected = c->text(c->get(view, "mark"));
    size_t n = c->count(rows);
    CTPoint pts[64]; // Schema bounds marks to 64.
    for (size_t i = 0; i < n; i++) pts[i] = position(c, m, c->at(rows, i));
    ct_curve(&b, pts, n, b.ink.lane, 6);
    ct_curve(&b, pts, n, b.ink.trace, 2.5);
    for (size_t i = 0; i < n; i++) {
        const char *id = c->text(c->get(c->at(rows, i), "$id"));
        int active = selected && !strcmp(id, selected);
        if (active) {
            CTRect halo = {pts[i].x-12, pts[i].y-12, 24, 24};
            ct_panel(&b, halo, 12, b.ink.selected, 1, 2);
        }
        ct_node(&b, pts[i], 8, active);
    }
    return b.image;
}

static double unit(double t) { return fmin(1, fmax(0, t)); }

CTV ct_interact(CT *c, CTV values, CTV view, CTV event, CTV gesture) {
    Chart m = chart(c, view);
    CTPoint p = ct_point(c, event);
    CTV rows = c->get(values, "marks");
    CTV out = c->object(c);
    if (!out) return NULL;
    if (!strcmp(c->text(c->get(event, "phase")), "down")) {
        size_t n = c->count(rows);
        CTPoint pts[64];
        for (size_t i = 0; i < n; i++) pts[i] = position(c, m, c->at(rows, i));
        ptrdiff_t hit = ct_hit_nodes(p, pts, n, 12);
        CTV next = c->clone(c, view);
        if (!next) return NULL;
        CTV mark = hit < 0 ? c->str(c, "") : c->get(c->at(rows, hit), "$id");
        c->put(c, next, "mark", mark);
        c->put(c, out, "view", next);
        if (hit >= 0) {
            CTV g = c->object(c);
            if (!g) return NULL;
            c->put(c, g, "mark", mark);
            c->put(c, g, "x", c->num(c, p.x));
            c->put(c, g, "y", c->num(c, p.y));
            c->put(c, g, "dx", c->num(c, p.x - pts[hit].x));
            c->put(c, g, "dy", c->num(c, p.y - pts[hit].y));
            c->put(c, out, "gesture", g);
        }
        return out;
    }

    const char *id = c->text(c->get(gesture, "mark"));
    if (!id) return out;
    // Pure selection must never round-trip a floating coordinate via the axes.
    if (!c->get(gesture, "moved")) {
        if (p.x == c->number(c->get(gesture, "x")) &&
            p.y == c->number(c->get(gesture, "y"))) return out;
        CTV g = c->clone(c, gesture);
        if (!g) return NULL;
        c->put(c, g, "moved", c->boolean(c, 1));
        c->put(c, out, "gesture", g);
    }
    CTV original = c->byKey(rows, id);
    if (!original) return c->fail(c, "航标已移除");
    CTV row = c->clone(c, original), copy = c->clone(c, rows), route = c->clone(c, values);
    if (!row || !copy || !route) return NULL;
    double x = ct_unmap(m.x, p.x - c->number(c->get(gesture, "dx")));
    double y = ct_unmap(m.y, p.y - c->number(c->get(gesture, "dy")));
    c->put(c, row, "x", c->num(c, unit(x)));
    c->put(c, row, "y", c->num(c, unit(y)));
    c->setByKey(c, copy, id, row);
    c->put(c, route, "marks", copy);
    c->put(c, out, "values", route);
    return out;
}
