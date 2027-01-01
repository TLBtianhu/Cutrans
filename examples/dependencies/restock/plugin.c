#define _POSIX_C_SOURCE 200809L
#include "Cutrans.h"
#include <errno.h>
#include <stdio.h>
#include <time.h>

// 只有当前策略使用的字段才会进入本次计算。
static int suggested(CT *c, CTV bin) {
    const char *policy = c->text(c->get(bin, "policy"));
    int target;
    if (policy && !strcmp(policy, "cover")) {
        int daily = (int)c->number(c->get(bin, "daily"));
        int days = (int)c->number(c->get(bin, "days"));
        target = daily * days;
    } else {
        target = (int)c->number(c->get(bin, "target"));
    }
    int stock = (int)c->number(c->get(bin, "stock"));
    int pack = (int)c->number(c->get(bin, "pack"));
    if (stock >= target) return 0;
    return (target - stock + pack - 1) / pack;
}

// 公开格式 rack.boxes 保留货位顺序。计划由人确认，可能和即时建议不同。
CTV ct_render(CT *c, CTV values) {
    CTV bins = c->get(values, "bins"), plan = c->array(c);
    if (!bins || !plan) return NULL;
    size_t count = c->count(bins);
    for (size_t i = 0; i < count; ++i) {
        CTV bin = c->at(bins, i), entry = c->object(c);
        if (!bin || !entry) return NULL;
        CTV proposal = c->num(c, suggested(c, bin));
        if (!proposal) return NULL;
        c->put(c, entry, "bin", c->get(bin, "$id"));
        c->put(c, entry, "suggested", proposal);
        c->put(c, entry, "planned", c->get(bin, "boxes"));
        c->append(c, plan, entry);
    }
    return plan;
}

// 仅为验收版扩展并发窗口，记录 Unix 时间，便于和 Python 的 time.time_ns 对照。
static void mark(const char *phase, const char *key) {
    struct timespec ts;
    if (!clock_gettime(CLOCK_REALTIME, &ts))
        fprintf(stderr, "rack82 %s %s %lld%09ld\n", phase, key, (long long)ts.tv_sec, ts.tv_nsec);
}

CTV ct_action(CT *c, const char *name, CTV values, CTV args) {
    CTV bins = c->get(values, "bins"), bin;
    const char *key;
    if (!strcmp(name, "first")) {
        if (!c->count(bins)) return c->fail(c, "没有可计算的货位");
        bin = c->at(bins, 0);
        key = c->text(c->get(bin, "$id"));
    } else if (!strcmp(name, "adopt")) {
        key = c->text(c->get(args, "bin"));
        bin = key ? c->byKey(bins, key) : NULL;
    } else {
        return c->fail(c, "未知补货动作");
    }
    if (!bin || !key) return c->fail(c, "请选择现有货位");
    CTV proposal = c->num(c, suggested(c, bin));
    if (!proposal) return NULL;
    mark("entered", key);
    struct timespec delay = {0, 900000000};
    while (nanosleep(&delay, &delay) && errno == EINTR) {}

    CTV edited = c->clone(c, bin), rows = c->clone(c, bins), out = c->clone(c, values);
    if (!edited || !rows || !out) return NULL;
    c->put(c, edited, "boxes", proposal);
    c->setByKey(c, rows, key, edited);
    c->put(c, out, "bins", rows);
    mark("leaving", key);
    return out;
}
