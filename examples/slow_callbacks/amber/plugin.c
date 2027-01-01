#define _POSIX_C_SOURCE 200809L
#include "Cutrans.h"
#include <stdio.h>
#include <time.h>
#include <unistd.h>

// Wall-clock timestamps in nanoseconds use the same clock as Python's time.time_ns().
// Logging to stderr keeps the desktop's protocol streams and the work itself untouched.
static long long now(void) {
    struct timespec t;
    clock_gettime(CLOCK_REALTIME, &t);
    return (long long)t.tv_sec * 1000000000 + t.tv_nsec;
}
static void trace(const char *phase, long long token, int w, int h, int beads, int gold) {
    char buf[180];
    int n = snprintf(buf, sizeof buf, "AMBER %s %lld %lld %d %d %d %d\n",
                     phase, token, now(), w, h, beads, gold);
    if (n > 0 && n < sizeof buf) write(2,buf,n);
}

CTV ct_render(CT *c, CTV values) { return c->clone(c,values); }

CTV ct_draw(CT *c, CTV values, CTV view) {
    int w = c->number(c->get(c->request,"width"));
    int h = c->number(c->get(c->request,"height"));
    int count = c->number(c->get(values,"beads"));
    int gold = c->number(c->get(values,"gilded"));
    int guide = c->number(c->get(view,"guide"));
    void *buffer;
    CTV out = c->buffer(c,(size_t)w*h*4,&buffer);
    if (!out) return NULL;
    long long token = now();
    trace("begin",token,w,h,count,gold);
    if (count == 3) {
        struct timespec delay = {5,0};
        nanosleep(&delay,NULL);
    }
    uint8_t *p = buffer;
    double scale = ct_scale(c), unit = w/12.0, r = unit*.43 < h*.41 ? unit*.43 : h*.41;
    for (int y=0; y<h; y++) for (int x=0; x<w; x++) {
        int slot = (int)(x/unit);
        double a = (x+.5-(slot+.5)*unit)/r, b=(y+.5-h*.5)/r;
        double d = a*a + b*b;
        // The three-bead test plate is burgundy, the others teal.
        int red=count==3?139:16, green=count==3?25:91, blue=count==3?43:93;
        if (guide && x-slot*unit < scale) {
            red+=16; green+=16; blue+=16;
        }
        if (b*b < .0018) { red=220; green=184; blue=146; }
        if (slot<count && d<=1) {
            red=251-65*d; green=(gold?199:128)-61*d; blue=47-22*d;
            if ((a+.28)*(a+.28)+(b+.38)*(b+.38)<.038) { red=255; green=241; blue=194; }
        }
        *p++=red; *p++=green; *p++=blue; *p++=255;
    }
    trace("end",token,w,h,count,gold);
    return out;
}

CTV ct_interact(CT *c, CTV values, CTV view, CTV event, CTV gesture) {
    const char *phase = c->text(c->get(event,"phase"));
    CTV reply = c->object(c), next = c->clone(c,values);
    if (!phase || !reply || !next) return NULL;
    if (!strcmp(phase,"down")) {
        gesture = c->object(c);
        if (!gesture) return NULL;
        c->put(c,gesture,"width",c->get(event,"width"));
        c->put(c,reply,"gesture",gesture);
    }
    double w=c->number(c->get(gesture,"width"));
    if (w<=0) return c->fail(c,"缺少按下时的画幅");
    int count=1+(int)(12*c->number(c->get(event,"x"))/w);
    CTV beads=c->num(c,count>12?12:count);
    if (!beads) return NULL;
    c->put(c,next,"beads",beads);
    c->put(c,reply,"values",next);
    return reply;
}
