#include "Cutrans.h"

// Both rates come from the manifest's positive, decimal integer choices.
static int frame_rate(CT *c, CTV values, const char *field) {
    const char *s = c->text(c->get(values, field));
    if (!s) return 0;
    int fps = 0;
    while (*s) {
        if (*s < '0' || *s > '9' || fps >= 100) return 0;
        fps = 10 * fps + (*s++ - '0');
    }
    return fps;
}

CTV ct_render(CT *c, CTV values) {
    int capture = frame_rate(c, values, "captureFps");
    int timeline = frame_rate(c, values, "timelineFps");
    if (!capture || !timeline) return c->fail(c, "拍摄和回放帧率必须为正整数");

    double frames = capture * c->number(c->get(values, "seconds"));
    double angle = c->number(c->get(values, "angle"));
    CTV slate = c->clone(c, values);
    if (!slate) return NULL;

    CTV count = c->num(c, frames);
    CTV duration = c->num(c, frames / timeline);
    CTV exposure = c->num(c, 1000.0 * angle / (360.0 * capture));
    if (!count || !duration || !exposure) return NULL;
    c->put(c, slate, "frames", count);
    c->put(c, slate, "playbackSeconds", duration);
    c->put(c, slate, "exposureMs", exposure);
    return slate;
}

CTV ct_action(CT *c, const char *name, CTV values, CTV args) {
    (void)args;
    if (!name || strcmp(name, "nextTake")) return c->fail(c, "场记动作不存在");
    double take = c->number(c->get(values, "take"));
    if (take >= 999) return c->fail(c, "条次已达 999，请换场镜号并重设条次");

    CTV next = c->clone(c, values);
    CTV number = c->num(c, take + 1);
    CTV tail = c->boolean(c, 0);
    if (!next || !number || !tail) return NULL;
    c->put(c, next, "take", number);
    c->put(c, next, "tail", tail);
    return next;
}
