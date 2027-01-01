// Minimal ABI 49 worker. All callbacks are independent even for two readers
// of the same composition. Optional event logging is for the integration test.
#include "Cutrans.h"
#include <fcntl.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

static void event(int hue, const char *what, size_t extra) {
    const char *file = getenv("CT_PENDING_TEST_LOG");
    if (!file) return;
    int fd = open(file, O_WRONLY|O_APPEND|O_CREAT, 0600);
    if (fd < 0) return;
    char line[150];
    int n = snprintf(line, sizeof(line), "%d %s %llu %zu\n", hue, what,
                     (unsigned long long)(uintptr_t)pthread_self(), extra);
    if (n > 0 && (size_t)n < sizeof(line)) (void)write(fd, line, (size_t)n);
    close(fd);
}

typedef struct Job {
    unsigned char *pixels;
    int w, h, hue, delay, fail, immediate, reject;
    CTCompletion ticket;
    pthread_t worker;
    int submitted;
} Job;

// Smooth the edge within a one-pixel band, without a device-specific API.
static float coverage(float distance, float edge) {
    float t = 0.5f + edge - distance;
    return t <= 0 ? 0 : t >= 1 ? 1 : t*t*(3-2*t);
}

static int paint(Job *job) {
    CTCompletion ticket = job->ticket;
    for (int i = 0; i < job->delay; i += 5) {
        if (ticket.cancelled && ticket.cancelled(ticket.token)) return 0;
        usleep(1000 * ((job->delay-i < 5) ? job->delay-i : 5));
    }
    for (int y = 0; y < job->h; ++y) {
        if (ticket.cancelled && ticket.cancelled(ticket.token)) return 0;
        for (int x = 0; x < job->w; ++x) {
            unsigned char *p = job->pixels + 4 * ((size_t)y * job->w + x);
            float u = (float)x / job->w, v = (float)y / job->h;
            float unit = (float)(job->w < job->h ? job->w : job->h);
            float dx = (u-.54f)*job->w, dy = (v-.44f)*job->h;
            float d = __builtin_sqrtf(dx*dx + dy*dy);
            float disk = coverage(d, .286f*unit);
            float edge = coverage(d, .334f*unit) - coverage(d, .329f*unit);
            float band = coverage((.66f-v)*job->h + .26f*(u-.5f)*job->w, 0.f);
            float ridge = coverage((.82f-v)*job->h - .14f*(u-.5f)*job->w, 0.f);
            float red = 22 + job->hue/3 + 32*u + 70*v;
            float green = 38 + 43*(1-v) + 42*u;
            float blue = 67 + (255-job->hue)/4 + 52*u + 38*v;
            red += disk * (230-red);
            green += disk * (231-102*v-green);
            blue += disk * (170-85*v-blue);
            red += edge*(229-red);
            green += edge*(209-green);
            blue += edge*(215-blue);
            red += band*(114 + 36*u-red);
            green += band*(126 - 60*v-green);
            blue += band*(217 - 51*u-blue);
            red += ridge*(23 + 25*u-red);
            green += ridge*(38 + 23*u-green);
            blue += ridge*(93 + 46*u-blue);
            p[0] = (unsigned char)red;
            p[1] = (unsigned char)green;
            p[2] = (unsigned char)blue;
            p[3] = 255;
        }
    }
    return 1;
}

static void *render(void *data) {
    Job *job = data;
    event(job->hue, "paint", 4 * (size_t)job->w * job->h);
    int ok = paint(job);
    const char *error = !ok ? "cancelled" : job->fail ? "tile computation failed" : NULL;
    event(job->hue, !ok ? "cancel" : error ? "fail" : "done", 0);
    job->ticket.finish(job->ticket.token, error);
    event(job->hue, "exit", 0);
    return NULL;
}

static void start(void *data, CTCompletion ticket) {
    Job *job = data;
    job->ticket = ticket;
    event(job->hue, "start", 0);
    if (job->immediate) {
        render(job);
    } else if (job->reject || pthread_create(&job->worker, NULL, render, job)) {
        event(job->hue, "reject", 0);
        ticket.finish(ticket.token, "tile queue rejected");
    } else {
        job->submitted = 1;
    }
}

static void join_job(void *data) {
    Job *job = data;
    if (job->submitted) pthread_join(job->worker, NULL);
    event(job->hue, "join", 0);
    free(job);
}

// A separate resource in the test checks that graph cleanup follows join,
// including failed, cancelled and never-sampled output.
static void release_test(void *data) {
    event(*(int *)data, "release", 0);
    free(data);
}

CTV ct_render(CT *c, CTV values) {
    const char *mode = c->text(c->get(values, "mode"));
    Job spec = {
        .w = (int)c->number(c->get(c->request, "width")),
        .h = (int)c->number(c->get(c->request, "height")),
        .hue = (int)c->number(c->get(values, "hue")),
        .delay = (int)c->number(c->get(values, "delay")),
        .immediate = !strcmp(mode,"immediate"),
        .fail = !strcmp(mode,"fail"),
        .reject = !strcmp(mode,"reject")
    };
    if (c->number(c->get(values,"volatile"))) c->ephemeral(c);
    event(spec.hue, "render", c->cacheAvailable(c));
    if (getenv("CT_PENDING_TEST_LOG")) {
        int *probe = malloc(sizeof(*probe));
        if (!probe) return c->fail(c, "no probe");
        *probe = spec.hue;
        if (!c->resource(c, "demo.probe", probe, sizeof(*probe), release_test, NULL)) {
            free(probe);
            return NULL;
        }
    }
    void *p = NULL;
    CTV result = c->buffer(c, 4 * (size_t)spec.w * spec.h, &p);
    if (!result || !p) return NULL;
    spec.pixels = p;
    if (!strcmp(mode, "direct")) {
        paint(&spec);
        return result;
    }
    Job *job = malloc(sizeof(*job));
    if (!job) return c->fail(c, "no job");
    *job = spec;
    CTV reply = c->pending(c, result, job, start, join_job);
    if (!reply) free(job);
    return reply;
}
