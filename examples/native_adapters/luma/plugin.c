#include "Cutrans.h"
#include "luma.c"

#ifdef LUMA_PROFILE
#include <stdio.h>
#include <time.h>
static double now_ms(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec * 1000.0 + t.tv_nsec * 1e-6;
}
#endif

static int integer(CT *c, CTV values, const char *key) {
    return (int)c->number(c->get(values, key));
}

CTV ct_render(CT *c, CTV values) {
    int w = integer(c, c->request, "width");
    int h = integer(c, c->request, "height");
    if (w < 1 || h < 1) return c->fail(c, "需要有效画幅");
    size_t stride = (size_t)w * 4;
    uint64_t source = (uint64_t)c->number(c->get(values, "source"));
    if (!source) return c->fail(c, "请连接原图");
    /* Filter the entire image even for a sub-region, preserving edge context. */
    CTV request = c->clone(c, c->request);
    if (!request) return NULL;
    c->put(c, request, "region", NULL);
    CTV input = c->read(c, source, request);
    if (!input) return NULL;
    size_t size = 0;
    const uint8_t *src = c->data(input, &size);
    if (!src || size != stride*h) return c->fail(c, "原图与画幅不符");
    LumaSettings params = {integer(c, values, "radius"), integer(c, values, "strength"),
                           integer(c, values, "noise"), integer(c, values, "edge")};
    void *pixels = NULL, *work = NULL;
    CTV result = c->buffer(c, size, &pixels);
    if (!result || !c->buffer(c, sizeof(LumaColumn)*w, &work)) return NULL;
#ifdef LUMA_PROFILE
    c->ephemeral(c);
    double start = now_ms();
#endif
    int error = luma_apply(src, stride, pixels, stride, w, h, params, work, w);
#ifdef LUMA_PROFILE
    fprintf(stderr, "LUMA_MS %d %d %.6f\n", w, h, now_ms() - start);
#endif
    if (error) return c->fail(c, "Luma 处理失败");
    return result;
}
