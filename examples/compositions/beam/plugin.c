#include "Cutrans.h"

// 键只在各自的数组内唯一。灯位由三段键共同确定。
static const char *const lists[] = {"zones", "stands", "lamps"};
static const char *const keys[] = {"zone", "stand", "lamp"};

static CTV find_lamp(CT *c, CTV values, CTV pick) {
    CTV row = values;
    for (int i = 0; i < 3; ++i) {
        CTV rows = c->get(row, lists[i]);
        row = c->byKey(rows, c->text(c->get(pick, keys[i])));
        if (!row) return NULL;
    }
    return row;
}

static CTV monitor(CT *c, CTV values, CTV view) {
    // 固定灯位被删除后不能自动改为控制输出灯。
    return c->number(c->get(view, "locked")) ? view : c->get(values, "cue");
}

CTV ct_render(CT *c, CTV values) {
    CTV cue = c->get(values, "cue");
    CTV lamp = find_lamp(c, values, cue);
    CTV output = c->clone(c, cue);
    if (!output) return NULL;
    CTV level = lamp && c->number(c->get(lamp, "lit")) ?
        c->get(lamp, "level") : c->num(c, 0);
    if (!level) return NULL;
    c->put(c, output, "level", level);
    return output;
}

// 横坐标对应设定亮度。关灯时刻度仍在，光斑熄灭。
CTV ct_draw(CT *c, CTV values, CTV view) {
    CTV lamp = find_lamp(c, values, monitor(c, values, view));
    double level = lamp ? c->number(c->get(lamp, "level")) * .01 : 0.;
    int lit = lamp && c->number(c->get(lamp, "lit"));
    int ticks = c->number(c->get(view, "ticks")) != 0;
    size_t w = (size_t)c->number(c->get(c->request, "width"));
    size_t h = (size_t)c->number(c->get(c->request, "height"));
    if (!w || !h || w > SIZE_MAX / h / 4) return c->fail(c, "画幅无效");
    void *bytes;
    CTV image = c->buffer(c, w*h*4, &bytes);
    if (!image) return NULL;
    uint8_t *p = bytes;
    for (size_t i = 0; i < h; ++i) {
        double y = (i+.5)/h;
        for (size_t j = 0; j < w; ++j) {
            double x = (j+.5)/w;
            double dx = (x-level)*w/h;
            double glow = lit ? level/(1.+dx*dx*6.+y*y*3.) : 0.;
            double step = x*10.;
            double tick = (step-(int)step)*w/10.;
            int mark = ticks && tick < 1.5 && y > .79 && y < .91;
            int cursor = lamp && dx > -.013 && dx < .013 && y > .23 && y < .75;
            int track = y > .46 && y < .54;
            int fill = track && x < level;
            *p++ = cursor ? 255 : fill ? 252 : mark ? 156 : track ? 71 : 21+183*glow;
            *p++ = cursor ? 255 : fill ? 188 : mark ? 168 : track ? 81 : 29+114*glow;
            *p++ = cursor ? 246 : fill ?  98 : mark ? 185 : track ? 91 : 42+ 36*glow;
            *p++ = 255;
        }
    }
    return image;
}

CTV ct_interact(CT *c, CTV values, CTV view, CTV event, CTV gesture) {
    CTV reply = c->object(c);
    if (!reply) return NULL;
    const char *phase = c->text(c->get(event, "phase"));
    if (phase && !strcmp(phase, "down")) {
        CTV pick = monitor(c, values, view);
        if (!find_lamp(c, values, pick)) return c->fail(c, "请先选定灯位");
        gesture = c->object(c);
        if (!gesture) return NULL;
        for (int i = 0; i < 3; ++i)
            c->put(c, gesture, keys[i], c->get(pick, keys[i]));
        c->put(c, gesture, "width", c->get(event, "width"));
        c->put(c, reply, "gesture", gesture);
    }
    double width = c->number(c->get(gesture, "width"));
    if (width <= 0) return c->fail(c, "缺少调光范围");
    // 绝对亮度只依赖按下时的灯位和画幅，允许另一窗口同时重排。
    CTV row = c->clone(c, values);
    if (!row) return NULL;
    c->put(c, reply, "values", row);
    for (int i = 0; i < 3; ++i) {
        CTV rows = c->clone(c, c->get(row, lists[i]));
        if (!rows) return NULL;
        const char *id = c->text(c->get(gesture, keys[i]));
        CTV selected = c->byKey(rows, id);
        if (!selected) return c->fail(c, "灯位已不存在");
        c->put(c, row, lists[i], rows);
        row = c->clone(c, selected);
        if (!row) return NULL;
        c->setByKey(c, rows, id, row);
    }
    CTV level = c->num(c, (int)(100.*c->number(c->get(event, "x"))/width+.5));
    if (!level) return NULL;
    c->put(c, row, "level", level);
    return reply;
}
