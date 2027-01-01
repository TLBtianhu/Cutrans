#include "Cutrans.h"
#include <errno.h>
#include <stdio.h>
#include <time.h>
#include <unistd.h>

// 估算织缩余量 10%（向上取整到厘米），另留 30 cm 上机。
static int cut_length(CT *c, CTV row) {
    int length = (int)c->number(c->get(row, "length"));
    return (length * 11 + 9) / 10 + 30;
}

CTV ct_render(CT *c, CTV values) {
    CTV rows = c->get(values, "runs");
    CTV cuts = c->array(c);
    if (!cuts) return NULL;
    for (size_t i = 0; i < c->count(rows); ++i) {
        CTV row = c->at(rows, i);
        CTV cut = c->clone(c, row);
        CTV matched = c->boolean(c, c->number(c->get(row, "warp")) == cut_length(c, row));
        if (!cut || !matched) return NULL;
        c->put(c, cut, "matchesEstimate", matched);
        c->append(c, cuts, cut);
    }
    return cuts;
}

static long long ns(clockid_t clock) {
    struct timespec ts;
    if (clock_gettime(clock, &ts)) return -1;
    return (long long)ts.tv_sec * 1000000000LL + ts.tv_nsec;
}

// 反复扫描 0 至 10% 的余量，步长为一个基点，取覆盖全部情形的最短裁长。
// 轮换扫描起点使每批计算都要执行。运行时长只改变批数，不改变答案。
static int scan(int length, unsigned long long batch) {
    int worst = 0;
    for (int i = 0; i <= 1000; ++i) {
        int bps = (int)((batch + i) % 1001);
        int cm = (length * (10000 + bps) + 9999) / 10000 + 30;
        if (cm > worst) worst = cm;
    }
    return worst;
}

// 单次写入 stderr，桌面进程外记录。单调时钟与 Python 使用同一时间基准。
static long long trace(const char *key, const char *phase, unsigned long long batches) {
    long long wall = ns(CLOCK_MONOTONIC);
    long long cpu = ns(CLOCK_THREAD_CPUTIME_ID);
    char line[192];
    int n = snprintf(line, sizeof line, "FLAX %s %s %lld %lld %llu\n",
                     key, phase, wall, cpu, batches);
    if (n > 0 && (size_t)n < sizeof line) (void)write(STDERR_FILENO, line, (size_t)n);
    return wall;
}

CTV ct_action(CT *c, const char *name, CTV values, CTV args) {
    if (strcmp(name, "plan")) return c->fail(c, "未知动作");
    CTV rows = c->get(values, "runs");
    CTV run = c->get(args, "run");
    const char *key = c->text(run);
    CTV row = key ? c->byKey(rows, key) : NULL;
    if (!row) return c->fail(c, "请先选定织件");
    int length = cut_length(c, row);

    unsigned long long batches = 0;
    long long start = trace(key, "begin", 0);
    if (start < 0) return c->fail(c, "无法读取单调时钟");
    if (c->number(c->get(args, "stress"))) {
        int input = (int)c->number(c->get(row, "length"));
        long long current;
        do {
            int candidate = scan(input, batches++);
            if (candidate != length) return c->fail(c, "织缩余量复核失败");
            current = ns(CLOCK_MONOTONIC);
            if (current < 0) return c->fail(c, "无法读取单调时钟");
        } while (current - start < 5000000000LL);
    } else {
        struct timespec delay = {5, 0};
        while (nanosleep(&delay, &delay) < 0) {
            if (errno != EINTR) return c->fail(c, "延时失败");
        }
    }
    CTV next = c->clone(c, values);
    CTV list = c->clone(c, rows);
    CTV edited = c->clone(c, row);
    CTV result = c->num(c, length);
    if (!next || !list || !edited || !result) return NULL;
    c->put(c, edited, "warp", result);
    c->setByKey(c, list, key, edited);
    c->put(c, next, "runs", list);
    trace(key, "end", batches);
    return next;
}
