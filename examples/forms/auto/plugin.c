#include "Cutrans.h"

CTV ct_render(CT *c, CTV values) {
    const double duration = c->number(c->get(values, "duration"));
    const double fps = c->number(c->get(values, "fps"));
    const double extra = c->number(c->get(values, "includeHandles"))
        ? 2 * c->number(c->get(values, "handleFrames")) : 0;

    // 成片长度取最近的整帧，半帧向上取整。再短的镜头也占一帧。
    const uint32_t rounded = (uint32_t)(duration * fps + 0.5);
    const uint32_t frames = rounded ? rounded : 1;
    CTV result = c->object(c);
    if (!result) return NULL;
    CTV cut = c->num(c, frames);
    if (!cut) return NULL;
    CTV total = c->num(c, frames + extra);
    if (!total) return NULL;
    c->put(c, result, "shot", c->get(values, "shot"));
    c->put(c, result, "cutFrames", cut);
    c->put(c, result, "totalFrames", total);
    return result;
}
