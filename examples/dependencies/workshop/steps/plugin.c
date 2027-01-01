#include "../panel.h"

CTV ct_draw(CT *c, CTV values, CTV view) {
    (void)view;
    Panel p;
    if (!begin_panel(c, &p)) return c->fail(c, "未能创建班额加减器");
    double w = p.w, h = p.h;
    box(p, 0, 0, w, h, 0, 0xf1eee6);
    for (int i = 0; i < 2; i++) {
        int n = quota(c, values, i);
        double y = (.25+i*.50)*h;
        unsigned accent = i ? 0x9d4c23 : 0x146254;
        char text[32];
        snprintf(text, sizeof text, "%s班    %d 人", i ? "下午" : "上午", n);
        label(p, .50*w, y, .43*w, accent, text);
        for (int side = 0; side < 2; side++) {
            double x = (.125+.75*side)*w;
            box(p, x-.1*w, y-.18*h, .2*w, .36*h, 6,
                (side ? n == 12 : n == 0) ? 0xbbbbba : accent);
            label(p, x, y, .17*w, 0xffffff, side ? "＋" : "－");
        }
    }
    return end_panel(p);
}

CTV ct_interact(CT *c, CTV values, CTV view, CTV event, CTV gesture) {
    (void)view;
    (void)gesture;
    CTV reply = c->object(c);
    if (!reply) return NULL;
    const char *phase = c->text(c->get(event, "phase"));
    if (!phase) return c->fail(c, "缺少手势阶段");
    if (strcmp(phase, "down")) return reply;
    double x = c->number(c->get(event, "x")) / c->number(c->get(event, "width"));
    if (x >= .25 && x < .75) return reply;
    int pm = c->number(c->get(event, "y")) >= .5*c->number(c->get(event, "height"));
    int n = quota(c, values, pm) + (x < .25 ? -1 : 1);
    return n < 0 || n > 12 ? reply : edit(c, reply, values, pm, n);
}
