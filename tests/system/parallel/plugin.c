// Test instrumentation only. No mutable globals, shared timers or callbacks
// into the editor. The probe channel cannot affect any computed value.
#include "Cutrans.h"
#include <errno.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
#include <unistd.h>

static void marker(int fd, const char *entry, const char *edge) {
    uint64_t thread = 0;
    pthread_threadid_np(NULL, &thread);
    char line[192];
    int n = snprintf(line, sizeof line, "%s %s %llu %llu %d", entry, edge,
                     (unsigned long long)clock_gettime_nsec_np(CLOCK_UPTIME_RAW),
                     (unsigned long long)thread, pthread_main_np());
    if (n > 0 && (size_t)n < sizeof line) (void)write(fd, line, (size_t)n);
}

static void stall(const char *entry) {
    const char *channel = getenv("CUTRANS_PROBE_FD");
    if (!channel) return;
    int fd = atoi(channel);
    if (fd < 3) return;
    struct timespec t = {5, 0};
    marker(fd, entry, "begin");
    while (nanosleep(&t, &t) && errno == EINTR) {}
    marker(fd, entry, "end");
}

static double get(CT *c, CTV obj, const char *name) {
    return c->number(c->get(obj, name));
}

CTV ct_validate(CT *c, CTV values) {
    // Precisely one input shape is slow. A concurrent change to "other"
    // needs a fresh validation of the merged proposal, which is fast.
    double key = get(c, values, "validate");
    if (key != 0 && key == get(c, values, "other")) stall("ct_validate");
    return get(c, values, "input") < 0 ? c->str(c, "输入不能为负数") : NULL;
}

CTV ct_render(CT *c, CTV values) {
    if (get(c, c->request, "t") == 79) stall("ct_render");
    CTV result = c->object(c);
    c->put(c, result, "result", c->get(values, "input"));
    return result;
}

CTV ct_draw(CT *c, CTV values, CTV view) {
    (void)view;
    int slow = get(c, values, "drawing") != 0;
    int sample = get(c, c->request, "t") == 79;
    int red = sample ? (int)get(c,values,"other") : (slow ? 215 : 28);
    if (slow || sample) stall("ct_draw");
    size_t n = get(c, c->request, "width") * get(c, c->request, "height");
    void *data;
    CTV out = c->buffer(c, 4*n, &data);
    if (!out) return NULL;
    uint8_t *p = data;
    for (size_t i = 0; i < n; ++i) {
        *p++ = (uint8_t)red;
        *p++ = slow ? 46 : 152;
        *p++ = slow ? 46 : 138;
        *p++ = 255;
    }
    return out;
}

CTV ct_action(CT *c, const char *name, CTV values, CTV args) {
    (void)args;
    if (strcmp(name, "double")) return c->fail(c, "未知动作");
    stall("ct_action");
    CTV next = c->clone(c, values);
    c->put(c, next, "output", c->num(c, 2 * get(c, values, "input")));
    return next;
}

CTV ct_interact(CT *c, CTV values, CTV view, CTV event, CTV gesture) {
    (void)view;
    (void)gesture;
    CTV reply = c->object(c);
    if (!strcmp(c->text(c->get(event, "phase")), "up")) {
        stall("ct_interact");
        CTV next = c->clone(c, values);
        c->put(c, next, "output", c->num(c, 3 * get(c, values, "input")));
        c->put(c, reply, "values", next);
    }
    return reply;
}

CTV ct_locate(CT *c, CTV values) {
    (void)values;
    stall("ct_locate");
    CTV list = c->array(c);
    c->append(c, list, ct_location_hit(c, c->get(c->request, "position")));
    return list;
}
