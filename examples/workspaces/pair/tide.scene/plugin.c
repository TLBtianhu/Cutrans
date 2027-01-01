#include "Canvas.h"

static const double horizon = .59;

static const char *field(double t, int boat) {
    if (t < 1.) return boat ? "dayBoat" : "daySun";
    return boat ? "lateBoat" : "lateSun";
}

static void rect(CTCanvas *b, double x, double y, double w, double h, unsigned col) {
    ct_panel(b, (CTRect){x*b->w, y*b->h, w*b->w, h*b->h}, 0, col, 1, 0);
}

static void disk(CTCanvas *b, double x, double y, double r, unsigned col, double stroke) {
    double d = r * fmin(b->w, b->h);
    ct_panel(b, (CTRect){x*b->w-d, y*b->h-d, 2*d, 2*d}, d, col, 1, stroke);
}

static unsigned blend(unsigned from, unsigned to, double f) {
    unsigned rgb = 0;
    for (int i = 0; i < 24; i += 8) {
        double v = ((from >> i)&255)*(1.-f) + ((to >> i)&255)*f;
        rgb |= (unsigned)(v+.5) << i;
    }
    return rgb;
}

// Both stills have a sun and a sailboat. Only the editor adds selection outlines.
CTV ct_render(CT *c, CTV values) {
    CTCanvas b = {0};
    b.width = (size_t)c->number(c->get(c->request, "width"));
    b.height = (size_t)c->number(c->get(c->request, "height"));
    if (!b.width || !b.height || b.width > INT32_MAX / 4 / b.height)
        return c->fail(c,"Invalid poster dimensions");
    b.k = 1;
    b.w = b.width;
    b.h = b.height;
    void *data = NULL;
    b.image = c->buffer(c, 4*b.width*b.height, &data);
    if (!data) return NULL;
    b.pixels = data;
    double t = c->number(c->get(c->request, "t"));
    int late = t >= 1.;
    double sun = c->number(c->get(values, field(t, 0)));
    double boat = c->number(c->get(values, field(t, 1)));
    double altitude = late ? .449 : .294;
    unsigned glow = late ? 0xffdc9a : 0xfffae0;
    unsigned hull = late ? 0x282343 : 0x124359;
    for (size_t i = 0; i < b.height; i++) {
        double y = (i+.5)/b.h;
        unsigned col = y < horizon
            ? blend(late ? 0x623771 : 0x44b5c2, late ? 0xff8962 : 0xffe8be, y/horizon)
            : blend(late ? 0x995583 : 0x168e99, hull, (y-horizon)/(1.-horizon));
        uint8_t *p = b.pixels + 4*i*b.width;
        for (size_t j = 0; j < b.width; j++, p += 4) {
            p[0] = col >> 16; p[1] = col >> 8; p[2] = col; p[3] = 255;
        }
    }
    disk(&b, sun, altitude, .13, glow, 0);
    // Stacked headlands and a broken reflection.
    for (int i = 0; i < 7; i++) {
        double y = .47 + i*.017;
        rect(&b, 0, y, .11+i*.049, horizon-y, late ? 0x834263 : 0x65a6a0);
        rect(&b, .92-i*.036, y+.034, .10+i*.036, horizon-y-.034, late ? 0x68315a : 0x368a91);
    }
    for (int i = 0; i < 14; i++) {
        double w = .21 - i*.013;
        rect(&b, sun-w*.5+(i%3-1)*.019, .598+i*.024, w, .006, glow);
    }
    for (int i = 0; i < 22; i++) {
        double u = i/22.;
        rect(&b, boat-.011-u*.061, .655+u*.137, .005+u*.061, .0067, 0xfff5dd);
        rect(&b, boat+.002, .675+u*.117, .002+u*.072, .0058, late ? 0xffb85a : 0xef6241);
    }
    rect(&b, boat-.005, .647, .006, .157, hull);
    for (int i = 0; i < 6; i++)
        rect(&b, boat-.101+i*.006, .803+i*.006, .202-i*.012, .0064, hull);
    rect(&b, boat-.073, .844, .169, .004, glow);
    return b.image;
}

CTV ct_draw(CT *c, CTV values, CTV view) {
    CTV src = c->preview(c);
    if (!src) return NULL;
    const char *selected = c->text(c->get(view, "selected"));
    if (!selected || !strcmp(selected, "none")) return src;
    CTCanvas b;
    if (!ct_canvas(c, &b)) return NULL;
    size_t n = 0;
    const void *data = c->data(src, &n);
    if (!data || n != b.width*b.height*4) return c->fail(c, "Expected a full poster");
    memcpy(b.pixels, data, n);
    int boat = !strcmp(selected, "boat");
    double t = c->number(c->get(c->request, "t"));
    double x = c->number(c->get(values, field(t, boat)));
    double y = boat ? .75 : (t < 1. ? .294 : .449);
    disk(&b, x, y, .16, 0x152940, 3.4);
    disk(&b, x, y, .16, 0xffffff, 1.6);
    return b.image;
}

CTV ct_interact(CT *c, CTV values, CTV view, CTV event, CTV gesture) {
    CTV result = c->object(c);
    double w = c->number(c->get(c->request, "width"));
    if (!strcmp(c->text(c->get(event, "phase")), "down")) {
        int boat = c->number(c->get(event, "y")) >= horizon*c->number(c->get(c->request, "height"));
        double t = c->number(c->get(event, "t"));
        CTV pick = c->clone(c, view);
        c->put(c, pick, "selected", c->str(c, boat ? "boat" : "sun"));
        c->put(c, result, "view", pick);
        gesture = c->object(c);
        c->put(c, gesture, "field", c->str(c, field(t, boat)));
        c->put(c, result, "gesture", gesture);
    }
    const char *target = c->text(c->get(gesture, "field"));
    if (!target || !(w > 0)) return c->fail(c, "Missing capture");
    CTV copy = c->clone(c, values);
    c->put(c, copy, target, c->num(c, c->number(c->get(event, "x"))/w));
    c->put(c, result, "values", copy);
    return result;
}
