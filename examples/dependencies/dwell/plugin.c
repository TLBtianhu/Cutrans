#include "Cutrans.h"
#include <stdio.h>
#include <time.h>

static const char *target(CT *c, CTV values) {
    const char *cue = c->text(c->get(values, "cue"));
    if (cue && *cue) return cue;
    CTV query = c->object(c);
    if (!query) return NULL;
    c->put(c, query, "field", c->str(c, "stars"));
    c->put(c, query, "from", c->num(c, 1));
    CTV keys = c->selectKeys(c, "/cards", query);
    return keys && c->count(keys) ? c->text(c->at(keys, 0)) : NULL;
}

static CTV duration(CT *c, CTV values, CTV row) {
    const char *mode = c->text(c->get(row, "mode"));
    if (!mode) return NULL;
    if (strcmp(mode, "fixed") == 0) return c->get(row, "fixed");
    const unsigned char *p = (const unsigned char *)c->text(c->get(row, "line"));
    double speed = c->number(c->get(values, "speed"));
    if (!p || speed <= 0) return NULL;
    // 按 UTF-8 码点数估算，保留标点。向上取整到毫秒。
    size_t count = 0;
    for (; *p; p++) if ((*p & 0xc0) != 0x80) count++;
    return c->num(c, (count * 1000 + (size_t)speed - 1) / (size_t)speed);
}

CTV ct_render(CT *c, CTV values) {
    CTV out = c->object(c);
    if (!out) return NULL;
    const char *key = target(c, values);
    if (!key) return out;
    CTV card = c->byKey(c->get(values, "cards"), key);
    if (!card) return c->fail(c, "找不到指定字幕");
    c->put(c, out, "key", c->str(c, key));
    c->put(c, out, "line", c->get(card, "line"));
    c->put(c, out, "dwell", c->get(card, "dwell"));
    return out;
}

// 仅用于盲测，和客户端 time.time_ns() 共用系统实时时钟。
static void mark(const char *phase) {
    struct timespec t;
    clock_gettime(CLOCK_REALTIME, &t);
    fprintf(stderr, "booth %s %lld%09ld\n", phase, (long long)t.tv_sec, t.tv_nsec);
}

CTV ct_action(CT *c, const char *name, CTV values, CTV args) {
    (void)name;
    const char *key = target(c, values);
    if (!key) return c->fail(c, "请指定字幕，或给至少一条字幕加星");
    CTV cards = c->get(values, "cards");
    CTV source = c->byKey(cards, key);
    if (!source) return c->fail(c, "指定字幕不存在");
    CTV amount = duration(c, values, source);
    if (!amount) return c->fail(c, "无法计算停留时间");

    int delay = (int)c->number(c->get(args, "delay"));
    if (delay) mark("begin");
    for (int done = 0; done < delay; done += 20) {
        if (!c->progress(c, (double)done / delay, "估算字幕停留时间"))
            return c->fail(c, "已取消估算");
        int step = delay - done < 20 ? delay - done : 20;
        struct timespec wait = {0, step * 1000000L};
        nanosleep(&wait, NULL);
    }
    if (delay) mark("end");

    CTV next = c->clone(c, values), rows = c->clone(c, cards), card = c->clone(c, source);
    if (!next || !rows || !card) return NULL;
    c->put(c, card, "dwell", amount);
    c->setByKey(c, rows, key, card);
    c->put(c, next, "cards", rows);
    return next;
}
