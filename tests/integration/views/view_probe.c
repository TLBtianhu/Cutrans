// Public SDK probe. Named rendezvous points are used only by the test process.
#include "Cutrans.h"
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

static int pause_at(int n) {
    const char *dir = getenv("CT_VIEW_RENDEZVOUS");
    if (!dir) return 1;
    char path[4096];
    snprintf(path, sizeof(path), "%s/%d.entered", dir, n);
    FILE *marker = fopen(path, "w");
    if (!marker) return 0;
    fclose(marker);
    snprintf(path, sizeof(path), "%s/%d.release", dir, n);
    for (int i = 0; i < 5000; ++i) {
        if (!access(path, F_OK)) return 1;
        usleep(2000);
    }
    return 0;
}

CTV ct_render(CT *c, CTV values) {
    CTV result = c->object(c);
    c->put(c, result, "reading", c->get(values, "position"));
    return result;
}

static double edge(CT *c, CTV values) {
    return 0.1875 + 0.5 * c->number(c->get(values, "position"));
}

CTV ct_draw(CT *c, CTV values, CTV view) {
    double probe = c->number(c->get(c->request, "probe"));
    int w = c->number(c->get(c->request, "width"));
    int h = c->number(c->get(c->request, "height"));
    const double x = edge(c, values) * w;
    if ((probe == 101 || probe == 102 || probe == 104) && !pause_at((int)probe))
        return c->fail(c, "draw timeout");
    void *bytes;
    CTV image = c->buffer(c, (size_t)w * h * 4, &bytes);
    if (!image) return NULL;
    unsigned char *p = bytes;
    for (int row = 0; row < h; ++row) {
        for (int col = 0; col < w; ++col) {
            int hit = x <= col && col < x + w * .125 && row >= h * .375 && row < h * .625;
            *p++ = hit ? 251 : 24;
            *p++ = hit ? 151 : 44;
            *p++ = hit ? 51 : 64;
            *p++ = 255;
        }
    }
    CTV result = c->object(c), targets = c->array(c), grip = c->object(c);
    c->put(c, grip, "key", c->str(c, "/meters/@east/position"));
    c->put(c, grip, "action", c->str(c, "drag"));
    c->put(c, grip, "label", c->str(c, "手柄"));
    c->put(c, grip, "unit", c->str(c, "%"));
    c->put(c, grip, "value", c->num(c, 100 * c->number(c->get(values, "position"))));
    c->put(c, grip, "x", c->num(c, x));
    c->put(c, grip, "y", c->num(c, h * .375));
    c->put(c, grip, "w", c->num(c, probe == 202 ? w : w * .125));
    c->put(c, grip, "h", c->num(c, h * .25));
    c->append(c, targets, grip);
    if (probe == 201) c->append(c, targets, grip);
    // A single visible handle may expose several coincident controls.
    // Reuse a key across actions and an action across keys, crossing a page.
    if (probe == 203) {
        CTV focus = c->clone(c, grip);
        c->put(c, focus, "action", c->str(c, "focus"));
        c->append(c, targets, focus);
        for (int i = 0; i < 66; ++i) {
            char key[64];
            snprintf(key, sizeof(key), "/meters/@row-%d/position", i);
            CTV other = c->clone(c, grip);
            c->put(c, other, "key", c->str(c, key));
            c->append(c, targets, other);
        }
    }
    c->put(c, result, "output", image);
    c->put(c, result, "targets", targets);
    return result;
}

CTV ct_interact(CT *c, CTV values, CTV view, CTV event, CTV gesture) {
    double x = c->number(c->get(event, "x")) / c->number(c->get(event, "width"));
    double y = c->number(c->get(event, "y")) / c->number(c->get(event, "height"));
    if (!strcmp(c->text(c->get(event, "phase")), "down")) {
        if (x < edge(c, values) || x >= edge(c, values) + .125 || y < .375 || y >= .625)
            return c->fail(c, "missed handle");
        if (c->number(c->get(event, "probe")) == 103 && !pause_at(103))
            return c->fail(c, "pointer timeout");
    }
    double value = (x - .25) * 2;
    CTV reply = c->object(c), next = c->clone(c, values);
    c->put(c, next, "position", c->num(c, value < 0 ? 0 : value > 1 ? 1 : value));
    c->put(c, reply, "values", next);
    return reply;
}
