#include "../panel.h"

CTV ct_draw(CT *c, CTV values, CTV view) {
    Panel p;
    if (!begin_panel(c, &p)) return c->fail(c, "未能创建班额面板");
    int pm = c->number(c->get(view, "afternoon")) != 0;
    int seats = quota(c, values, pm);
    double w = p.w, h = p.h, unit = w/13;
    unsigned accent = pm ? 0xffbe78 : 0x72dfc8, ink = 0x142237;
    box(p, 0, 0, w, h, 0, ink);
    for (int i = 0; i < 2; i++) {
        box(p, (.013+i*.30)*w, .07*h, .274*w, .33*h, 6, i == pm ? accent : 0x263c56);
        char text[32];
        snprintf(text, sizeof text, "%s班   %d", i ? "下午" : "上午", quota(c, values, i));
        label(p, (.15+i*.30)*w, .235*h, .244*w, i == pm ? ink : 0xd2dbee, text);
    }
    char total[32];
    snprintf(total, sizeof total, "全天   %d 人", seats + quota(c, values, !pm));
    label(p, .80*w, .235*h, .355*w, 0xffffff, total);

    for (int i = 0; i <= 12; i++) {
        box(p, (i+.075)*unit, .505*h, .85*unit, .405*h, 5,
            i == seats ? accent : 0x263c56);
        char n[4];
        snprintf(n, sizeof n, "%d", i);
        label(p, (i+.5)*unit, .71*h, unit*.75, i == seats ? ink : 0xebf3ff, n);
    }
    return end_panel(p);
}

CTV ct_interact(CT *c, CTV values, CTV view, CTV event, CTV gesture) {
    CTV reply = c->object(c);
    if (!reply) return NULL;
    double x = c->number(c->get(event, "x")) / c->number(c->get(event, "width"));
    double y = c->number(c->get(event, "y")) / c->number(c->get(event, "height"));
    const char *phase = c->text(c->get(event, "phase"));
    if (!phase) return c->fail(c, "缺少手势阶段");
    // Pin the chosen session at down. Dragging a tab never changes seats.
    if (!strcmp(phase, "down")) {
        if (y < .45) {
            if (x < .60) {
                CTV next = c->clone(c, view);
                if (!next) return NULL;
                c->put(c, next, "afternoon", c->boolean(c, x >= .30));
                c->put(c, reply, "view", next);
            }
            return reply;
        }
        gesture = c->object(c);
        if (!gesture) return NULL;
        c->put(c, gesture, "pm", c->get(view, "afternoon"));
        c->put(c, reply, "gesture", gesture);
    }
    CTV pm = c->get(gesture, "pm");
    if (!pm) return reply;
    return edit(c, reply, values, c->number(pm) != 0, (int)(x*13));
}
