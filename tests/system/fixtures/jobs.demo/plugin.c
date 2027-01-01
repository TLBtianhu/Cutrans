#include "Cutrans.h"
#include <string.h>

extern int usleep(unsigned int);

static CTV files(CT *c, CTV values, CTV args) {
    const char *mode = c->text(c->get(args,"mode"));
    if (!strcmp(mode, "empty")) return values;
    if (!c->outputWrite(c, "校样.bin", 0, "?", 1)) return NULL;
    // Even if the caller ignores a failed write, it must poison publication.
    if (!strcmp(mode, "name")) {
        c->outputWrite(c, "../escape", 0, "!", 1);
        return values;
    }
    if (!strcmp(mode, "offset")) {
        c->outputWrite(c, "校样.bin", 2, "!", 1);
        return values;
    }
    if (!strcmp(mode, "store")) {
        void *p;
        c->store(c, "leak", c->buffer(c, 1, &p));
        return values;
    }
    if (!strcmp(mode, "logic")) return c->clone(c, values);
    if (!strcmp(mode, "fail")) return c->fail(c, "模拟导出失败");
    int steps = (int)c->number(c->get(args, "steps"));
    int ignore = !strcmp(mode, "ignore");
    uint8_t *size = c->memory->alloc(c->memory->context, 1, 1);
    if (!size) return c->fail(c, "scratch");
    CTV result = NULL;
    *size = (uint8_t)steps;
    for (int i = 0; i < steps; i++) {
        if (!c->progress(c, (double)i/steps, "正在写出") && !ignore) goto cleanup;
        usleep(20000);
        if (ignore && i > 0) continue;
        if (c->get(c->state,"dirty")) {
            c->fail(c, "state survived reset");
            goto cleanup;
        }
        c->put(c, c->state, "dirty", c->num(c, 1));
        void *p;
        if (!c->buffer(c, 1024 * 1024, &p)) goto cleanup;
        uint64_t source = c->number(c->get(values, "source"));
        CTV sample = source ? c->read(c, source, NULL) : values;
        *(uint8_t *)p = (uint8_t)c->number(c->get(sample, "seed"));
        if (!c->outputWrite(c, "校样.bin", 1 + i, p, 1) ||
            !c->outputWrite(c, "steps.bin", i, size, 1) || !c->outputReset(c)) goto cleanup;
        if (steps != (int)c->number(c->get(args, "steps")) ||
            !c->get(c->request, "width")) {
            c->fail(c, "lost roots");
            goto cleanup;
        }
    }
    if (ignore || c->outputWrite(c, "校样.bin", 0, size, 1)) result = values;
cleanup:
    c->memory->free(c->memory->context, size);
    return result;
}

CTV ct_render(CT *c, CTV values) {
    if (c->outputWrite || c->outputReset) return c->fail(c, "output leaked into render");
    // One equally sized allocation belongs to the upstream and to the
    // action. Neither should survive the end of a chunk.
    if (c->number(c->get(c->request, "t")) == 42) {
        void *p;
        if (!c->buffer(c, 1024 * 1024, &p)) return NULL;
    }
    return values;
}

CTV ct_action(CT *c, const char *name, CTV values, CTV args) {
    if (c->outputWrite) return files(c, values, args);
    if (c->outputReset) return c->fail(c, "inconsistent output callbacks");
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
