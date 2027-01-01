#include "Cutrans.h"

CTV ct_render(CT *c, CTV values) {
    uint64_t id = (uint64_t)c->number(c->get(values, "source"));
    size_t n = 0;
    const uint8_t *data = NULL;
    if (id) {
        CTV source = c->asset(c, id);
        if (!source || c->kind(source) != CT_BYTES) return c->fail(c, "无法读取原始素材");
        data = c->data(source, &n);
        if (!data && n) return c->fail(c, "字节读取失败");
    }

    // 比例的两个端点分别指向第一个和最后一个字节。
    size_t last = n ? n - 1 : 0;
    size_t pct = (size_t)c->number(c->get(values, "percent"));
    size_t offset = (last / 100) * pct + ((last % 100) * pct) / 100;
    size_t length = (size_t)c->number(c->get(values, "length"));
    int flip = c->number(c->get(values, "invert")) != 0;
    CTV out = c->object(c), levels = c->array(c);
    if (!out || !levels) return NULL;
    for (size_t i = 0; i < length && i < n - offset; ++i) {
        uint8_t byte = data[offset + i];
        CTV sample = c->num(c, flip ? 255 - byte : byte);
        if (!sample) return NULL;
        c->append(c, levels, sample);
    }
    CTV size = c->num(c, n), start = c->num(c, offset);
    if (!size || !start) return NULL;
    c->put(c, out, "size", size);
    c->put(c, out, "offset", start);
    c->put(c, out, "levels", levels);
    return out;
}

CTV ct_action(CT *c, const char *name, CTV values, CTV args) {
    if (strcmp(name, "seek")) return c->fail(c, "未知定位操作");
    CTV changed = c->clone(c, values);
    if (!changed) return NULL;
    c->put(c, changed, "percent", c->get(args, "percent"));
    return changed;
}

CTV ct_play(CT *c, CTV projection) {
    CTV levels = c->get(projection, "levels");
    size_t count = c->count(levels);
    size_t w = (size_t)c->number(c->get(c->request, "width"));
    size_t h = (size_t)c->number(c->get(c->request, "height"));
    void *bytes = NULL;
    CTV out = c->buffer(c, w * h * 4, &bytes);
    if (!out || !bytes) return NULL;
    for (size_t x = 0; x < w; ++x) {
        size_t v = count ? (size_t)c->number(c->at(levels, x * count / w)) : 0;
        for (size_t y = 0; y < h; ++y) {
            uint8_t *pixel = (uint8_t *)bytes + 4 * (y * w + x);
            int lit = (h - y) * 255 <= h * v;
            pixel[0] = lit ? 74 : 21;
            pixel[1] = lit ? 199 : 30;
            pixel[2] = lit ? 187 : 47;
            pixel[3] = 255;
        }
    }
    return out;
}
