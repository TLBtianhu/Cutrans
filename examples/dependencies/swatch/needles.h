// 两个独立 CTI 在编译时共用的格子坐标与画笔，无需运行时库。
#pragma once
#include "Cutrans.h"

typedef struct { double left, top, step; } Board;

static Board board(double w, double h) {
    double side = (w < h ? w : h) * .9;
    return (Board){ (w-side)*.5, (h-side)*.5, side/8 };
}

static void read_rows(CT *c, CTV values, int rows[8]) {
    for (int i=0; i<8; ++i) {
        char key[] = {'r','1'+i,0};
        rows[i] = (int)c->number(c->get(values,key));
    }
}

static double absolute(double x) { return x<0 ? -x : x; }
static double clamp01(double x) { return x<0 ? 0 : x>1 ? 1 : x; }

static uint32_t mix(uint32_t a, uint32_t b, double amount) {
    double f = clamp01(amount);
    uint32_t out = 0;
    for (int k=0; k<24; k+=8) {
        unsigned x = (a>>k)&255, y = (b>>k)&255;
        out |= (uint32_t)(x*(1-f)+y*f+.5) << k;
    }
    return out;
}

static inline void rgb(uint8_t *p, uint32_t color) {
    p[0] = color>>16;
    p[1] = color>>8;
    p[2] = color;
    p[3] = 255;
}

static void paint(int *row, int column, int fill) {
    if (fill) *row |= 128 >> column;
    else *row &= ~(128 >> column);
}

CTV ct_interact(CT *c, CTV values, CTV view, CTV event, CTV gesture) {
    CTV out = c->object(c);
    if (!out) return NULL;
    Board b = board(c->number(c->get(event,"width")), c->number(c->get(event,"height")));
    if (b.step<=0) return c->fail(c,"画板尺寸无效");
    double px = (c->number(c->get(event,"x")) - b.left)/b.step;
    double py = (c->number(c->get(event,"y")) - b.top)/b.step;
    if (px<0 || px>=8 || py<0 || py>=8) return out;
    int x = (int)px, y = (int)py, x0 = x, y0 = y;
    int down = !strcmp(c->text(c->get(event,"phase")), "down");
    if (!down && !c->get(gesture,"x")) return out;
    int fill;
    if (down) {
        char key[] = {'r','1'+y,0};
        fill = !((int)c->number(c->get(values,key)) & (128 >> x));
    } else {
        x0 = (int)c->number(c->get(gesture,"x"));
        y0 = (int)c->number(c->get(gesture,"y"));
        fill = (int)c->number(c->get(gesture,"fill"));
    }
    CTV next = c->object(c), copy = c->clone(c,values);
    if (!next || !copy) return NULL;
    c->put(c,next,"x",c->num(c,x));
    c->put(c,next,"y",c->num(c,y));
    c->put(c,next,"fill",c->boolean(c,fill));
    c->put(c,out,"gesture",next);

    // 从上一次命中的格子补齐线段。只读写线段经过的行。
    int mirror = c->number(c->get(view,"mirror")) != 0;
    int dx = (int)absolute(x-x0), dy = (int)absolute(y-y0);
    int steps = dx>dy ? dx : dy;
    for (int i=0; i<=steps; ++i) {
        double t = steps ? (double)i/steps : 0;
        int col = (int)(.5 + x0 + t*(x-x0));
        int row = (int)(.5 + y0 + t*(y-y0));
        char key[] = {'r','1'+row,0};
        int n = (int)c->number(c->get(copy,key));
        paint(&n,col,fill);
        if (mirror) paint(&n,7-col,fill);
        c->put(c,copy,key,c->num(c,n));
    }
    c->put(c,out,"values",copy);
    return out;
}
