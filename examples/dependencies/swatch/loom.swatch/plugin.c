#include "Cutrans.h"

static double unit(double x) {
    return x < 0 ? 0 : x > 1 ? 1 : x;
}

// 背景纱线与提花纱线正交。细小针脚逐渐减弱明暗，减少缩小时的条纹。
CTV ct_render(CT *c, CTV values) {
    uint64_t source = (uint64_t)c->number(c->get(values, "pattern"));
    CTV rows = c->read(c, source, NULL);
    if (!rows) return NULL;
    if (c->kind(rows) != CT_ARRAY || c->count(rows) != 8)
        return c->fail(c, "织样应有八行");
    unsigned char mask[8];
    for (int i = 0; i < 8; ++i) {
        CTV row = c->at(rows, i);
        double n = c->number(row);
        if (c->kind(row) != CT_NUMBER || !(n >= 0 && n <= 255) || n != (int)n)
            return c->fail(c, "针位应为 0 至 255 的整数");
        mask[i] = (unsigned char)n;
    }
    const char *dye = c->text(c->get(values, "dye"));
    const uint8_t indigo[] = {39,64,101}, brick[] = {164,66,40}, pine[] = {29,88,78};
    const uint8_t flax[] = {255,222,159};
    const uint8_t *ground = !strcmp(dye,"brick") ? brick : !strcmp(dye,"pine") ? pine : indigo;
    size_t w = c->number(c->get(c->request, "width"));
    size_t h = c->number(c->get(c->request, "height"));
    double pitch = (w < h ? w : h) / (8 * c->number(c->get(values, "repeat")));
    if (pitch <= 0 || w > SIZE_MAX / h / 4) return c->fail(c, "织片尺寸无效");
    void *bytes;
    CTV image = c->buffer(c, w*h*4, &bytes);
    if (!image) return NULL;
    uint8_t *p = bytes;
    double detail = unit((pitch-2)/5);
    for (size_t y = 0; y < h; ++y) {
        double v = (y + .5) / pitch;
        double b = 2*(v - (size_t)v) - 1;
        unsigned char row = mask[(size_t)v % 8];
        for (size_t x = 0; x < w; ++x) {
            double u = (x + .5) / pitch;
            double a = 2*(u - (size_t)u) - 1;
            int raised = row & (128 >> ((size_t)u % 8));
            const uint8_t *base = raised ? flax : ground;
            double along = raised ? a : b, across = raised ? b : a;
            double relief = 1 + detail*(.09 - .29*across*across - .08*along*along);
            for (int ch = 0; ch < 3; ++ch)
                *p++ = (uint8_t)(255*unit(base[ch]*relief/255));
            *p++ = 255;
        }
    }
    return image;
}
