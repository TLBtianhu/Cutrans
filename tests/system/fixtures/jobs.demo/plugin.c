#include "Cutrans.h"
#include <string.h>

extern int usleep(unsigned int);

CTV ct_render(CT *c, CTV values) {
    return values;
}

CTV ct_action(CT *c, const char *name, CTV values, CTV args) {
    CTV next = c->clone(c, values);
    if (!strcmp(name, "append")) {
        CTV rows = c->clone(c, c->get(values, "marks"));
        c->append(c, rows, c->object(c));
        c->put(c, next, "marks", rows);
        return next;
    }
    if (!strcmp(name, "inspect")) {
        CTV data = c->asset(c, c->number(c->get(args, "sample")));
        size_t length;
        const uint8_t *bytes = c->data(data, &length);
        if (!bytes || !length) return c->fail(c, "素材为空");
        c->put(c, next, "result", c->num(c, bytes[0]));
        return next;
    }
    if (!strcmp(name, "reset")) {
        c->put(c, next, "result", c->num(c, 0));
        return next;
    }

    void *dest;
    CTV caption = c->buffer(c, 5, &dest);
    memcpy(dest, "proof", 5);
    c->put(c, next, "caption", c->num(c, c->store(c,"proof.txt", caption)));
    if (!strcmp(name, "malformed")) {
        c->put(c, next, "seed", c->num(c, 999));
        return next;
    }
    int steps = (int)c->number(c->get(args, "steps"));
    const char *mode = c->text(c->get(args,"mode"));
    for (int i=0; i<steps; i++) {
        if (!c->progress(c, (double)i/steps, "正在排版") && strcmp(mode,"ignore"))
            return c->fail(c,"已响应取消");
        usleep(20000);
    }
    if (!strcmp(mode,"fail")) return c->fail(c,"模拟排版失败");

    uint64_t source = c->number(c->get(values,"source"));
    CTV input = source ? c->read(c, source, NULL) : values;
    CTV sample = c->buffer(c, 1, &dest);
    unsigned char seed = c->number(c->get(input,"seed"));
    *(unsigned char *)dest = seed;
    c->progress(c, 0.99, seed == 5 ? "原始刻度" : "更改刻度");
    c->put(c, next, "result", c->num(c, seed + c->number(c->get(c->request,"t"))));
    c->put(c, next, "sample", c->num(c, c->store(c,"sample.bin",sample)));
    return next;
}
