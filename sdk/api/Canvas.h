// Cutrans 0.49 · Immediate editor geometry in logical points. C11, no window dependency.
#pragma once
#include "Cutrans.h"
#include <math.h>

typedef struct { double x,y; } CTPoint;
typedef struct { double x,y,w,h; } CTRect;
typedef struct {
    unsigned background, lane, stripe, line, major, text, muted, accent,
             selected, trace, warning, error, disabled, onAccent, key, keyText,
             info, onSelected, control;
} CTInk;

// Semantic RGB, for editor chrome only. Never read appearance in ct_render.
static inline CTInk ct_ink(CT *c) {
    const char *s=c->text(c->appearance(c));
    const CTInk light={0xf3f6fa,0xfdfefe,0xeaf0f6,0xb9c9da,0x8398af,0x192231,0x526376,
                       0x087666,0x8e4200,0x914a05,0xa65508,0xb13e3d,0x75879b,0xffffff,0xc3cfdc,0x1b2533,
                       0x215f9a,0xffffff,0xdce6f1};
    const CTInk dark={0x10161f,0x1b2533,0x151d29,0x33445a,0x5b7190,0xdce6f2,0x9aadc4,
                      0x46bfae,0xffb74d,0xffe9b8,0xffd27a,0xe07a7a,0x5a6675,0x0c1a1c,0xc3cfdc,0x1b2533,
                      0x91bdff,0x271900,0x2d3d4e};
    return s && !strcmp(s,"dark") ? dark : light;
}

// Value domain [a,b] and point range [start,end] can both run backwards.
// No implicit clipping. A logarithmic axis needs strictly positive values.
typedef struct { double a,b,start,end; int logarithmic; } CTAxis;
static inline double ct_map(CTAxis axis,double value) {
    if (axis.a==axis.b || (axis.logarithmic && !(axis.a>0 && axis.b>0 && value>0))) return axis.start;
    if (value==axis.a) return axis.start;
    if (value==axis.b) return axis.end;
    double t=axis.logarithmic ? (log(value)-log(axis.a))/(log(axis.b)-log(axis.a))
                              : (value-axis.a)/(axis.b-axis.a);
    return axis.start+(axis.end-axis.start)*t;
}
static inline double ct_unmap(CTAxis axis,double point) {
    if (axis.start==axis.end || (axis.logarithmic && !(axis.a>0 && axis.b>0))) return axis.a;
    // Keep the exact edge even when exp(log(a)) or a+(b-a) would drift.
    if (point==axis.start) return axis.a;
    if (point==axis.end) return axis.b;
    double t=(point-axis.start)/(axis.end-axis.start);
    return axis.logarithmic ? exp(log(axis.a)+(log(axis.b)-log(axis.a))*t)
                            : axis.a+(axis.b-axis.a)*t;
}
// One label row. Submit candidates from left to right. Advance only on success.
static inline int ct_label_fit(double *next,double end,double left,double width,double gap) {
    if (!(width>0 && left>=*next && left+width<=end)) return 0;
    *next=left+width+fmax(0,gap);
    return 1;
}

static inline CTPoint ct_point(CT *c,CTV event) {
    const double k=ct_scale(c);
    CTPoint p={c->number(c->get(event,"x"))/k,c->number(c->get(event,"y"))/k};
    return p;
}
static inline int ct_hit_rect(CTPoint p,CTRect r) {
    return p.x>=r.x && p.y>=r.y && p.x<r.x+r.w && p.y<r.y+r.h;
}
static inline int ct_hit_node(CTPoint p,CTPoint node,double radius) {
    double x=p.x-node.x,y=p.y-node.y;
    return radius>=0 && x*x+y*y<=radius*radius;
}
// Closest node in a closed radius. Last painted wins on exact overlap.
static inline ptrdiff_t ct_hit_nodes(CTPoint p,const CTPoint *v,size_t n,double radius) {
    ptrdiff_t best=-1;
    for (size_t i=0;i<n;i++) {
        double d=hypot(p.x-v[i].x,p.y-v[i].y);
        if (d<=radius) { radius=d; best=(ptrdiff_t)i; }
    }
    return best;
}
static inline double ct_segment_distance(CTPoint p,CTPoint a,CTPoint b) {
    double dx=b.x-a.x,dy=b.y-a.y,x=p.x-a.x,y=p.y-a.y,d=dx*dx+dy*dy;
    double t=d>0 ? fmax(0,fmin(1,(x*dx+y*dy)/d)) : 0;
    return hypot(x-t*dx,y-t*dy);
}
// Index of the closest segment's first vertex. A miss returns -1.
static inline ptrdiff_t ct_hit_curve(CTPoint p,const CTPoint *v,size_t n,double tolerance) {
    ptrdiff_t best=-1;
    for (size_t i=1;i<n;i++) {
        double d=ct_segment_distance(p,v[i-1],v[i]);
        if (d<=tolerance) { tolerance=d; best=(ptrdiff_t)(i-1); }
    }
    return best;
}

// Optional vector backend. Rect stroke 0 fills. Supply both callbacks or use ct_canvas.
typedef struct {
    void *context;
    void (*rect)(void *,CTRect,double radius,unsigned rgb,double alpha,double stroke);
    void (*line)(void *,CTPoint,CTPoint,unsigned rgb,double alpha,double width);
} CTBrush;
typedef struct {
    double w,h,k;
    CTInk ink;
    CTBrush brush;
    CTV image;
    uint8_t *pixels;
    size_t width,height;
} CTCanvas;

static inline CTCanvas ct_surface(CT *c,CTBrush brush) {
    CTCanvas b={0};
    b.width=(size_t)c->number(c->get(c->request,"width"));
    b.height=(size_t)c->number(c->get(c->request,"height"));
    b.k=ct_scale(c); b.w=b.width/b.k; b.h=b.height/b.k;
    b.ink=ct_ink(c); b.brush=brush;
    return b;
}
// Opaque background. Blend in straight RGB at the pixel center.
static inline int ct_canvas(CT *c,CTCanvas *b) {
    CTBrush blank={0};
    *b=ct_surface(c,blank);
    if (!b->width || !b->height || b->width>INT32_MAX/4/b->height) return 0;
    size_t n=b->width*b->height;
    void *data=NULL;
    b->image=c->buffer(c,4*n,&data);
    if (!b->image || !data) return 0;
    b->pixels=(uint8_t *)data;
    unsigned rgb=b->ink.background;
    for (size_t i=0;i<n;i++) {
        uint8_t *p=b->pixels+4*i;
        p[0]=(uint8_t)(rgb>>16); p[1]=(uint8_t)(rgb>>8); p[2]=(uint8_t)rgb; p[3]=255;
    }
    return 1;
}
static inline void ct_canvas_blend(CTCanvas *b,size_t x,size_t y,unsigned rgb,double opacity) {
    if (!(opacity>0)) return;
    uint8_t *p=b->pixels+(y*b->width+x)*4;
    double a=fmin(1,opacity);
    for (int i=0;i<3;i++) p[i]=(uint8_t)(p[i]*(1-a)+((rgb>>(16-8*i))&255)*a+.5);
}
static inline size_t ct_canvas_bound(double pos,double k,size_t n) {
    return (size_t)fmin((double)n,fmax(0,pos*k));
}
static inline void ct_panel(CTCanvas *b,CTRect r,double radius,unsigned rgb,double opacity,double stroke) {
    if (!(r.w>0 && r.h>0 && opacity>0 && stroke>=0)) return;
    radius=fmax(0,fmin(radius,fmin(r.w,r.h)*.5));
    if (b->brush.rect) { b->brush.rect(b->brush.context,r,radius,rgb,opacity,stroke); return; }
    if (!b->pixels) return;
    if (!radius && !stroke) {
        double l=r.x*b->k,t=r.y*b->k,right=(r.x+r.w)*b->k,bottom=(r.y+r.h)*b->k;
        size_t x0=ct_canvas_bound(l,1,b->width),x1=ct_canvas_bound(ceil(right),1,b->width);
        size_t y0=ct_canvas_bound(t,1,b->height),y1=ct_canvas_bound(ceil(bottom),1,b->height);
        for (size_t y=y0;y<y1;y++) {
            double a=opacity*(fmin(y+1,bottom)-fmax(y,t));
            for (size_t x=x0;x<x1;x++) ct_canvas_blend(b,x,y,rgb,a*(fmin(x+1,right)-fmax(x,l)));
        }
        return;
    }
    double k=b->k,pad=stroke*.5+1/k;
    size_t x0=ct_canvas_bound(r.x-pad,k,b->width),x1=ct_canvas_bound(r.x+r.w+pad,k,b->width);
    size_t y0=ct_canvas_bound(r.y-pad,k,b->height),y1=ct_canvas_bound(r.y+r.h+pad,k,b->height);
    for (size_t y=y0;y<y1;y++) for (size_t x=x0;x<x1;x++) {
        double dx=fabs((x+.5)/k-r.x-.5*r.w)-.5*r.w+radius;
        double dy=fabs((y+.5)/k-r.y-.5*r.h)-.5*r.h+radius;
        double d=hypot(fmax(dx,0),fmax(dy,0))+fmin(fmax(dx,dy),0)-radius;
        if (stroke>0) d=fabs(d)-stroke*.5;
        ct_canvas_blend(b,x,y,rgb,opacity*fmin(1,.5-d*k));
    }
}
static inline void ct_stroke(CTCanvas *b,CTPoint p,CTPoint q,unsigned rgb,double alpha,double width) {
    if (!(width>0 && alpha>0)) return;
    if (b->brush.line) { b->brush.line(b->brush.context,p,q,rgb,alpha,width); return; }
    if (!b->pixels) return;
    double k=b->k,pad=width*.5+1/k;
    size_t x0=ct_canvas_bound(fmin(p.x,q.x)-pad,k,b->width),x1=ct_canvas_bound(fmax(p.x,q.x)+pad,k,b->width);
    size_t y0=ct_canvas_bound(fmin(p.y,q.y)-pad,k,b->height),y1=ct_canvas_bound(fmax(p.y,q.y)+pad,k,b->height);
    // Bound scan width even for a long diagonal.
    for (size_t y=y0;y<y1;y++) {
        double cy=(y+.5)/k;
        size_t left=x0,right=x1;
        if (p.y!=q.y) {
            double slope=(q.x-p.x)/(q.y-p.y),center=p.x+(cy-p.y)*slope,span=pad*(1+fabs(slope));
            size_t lo=ct_canvas_bound(center-span,k,b->width),hi=ct_canvas_bound(center+span,k,b->width);
            if (lo>left) left=lo;
            if (hi<right) right=hi;
        }
        for (size_t x=left;x<right;x++) {
            CTPoint v={(x+.5)/k,cy};
            double cover=.5+k*(width*.5-ct_segment_distance(v,p,q));
            ct_canvas_blend(b,x,y,rgb,alpha*fmin(1,cover));
        }
    }
}
static inline void ct_curve(CTCanvas *b,const CTPoint *v,size_t n,unsigned rgb,double width) {
    for (size_t i=1;i<n;i++) ct_stroke(b,v[i-1],v[i],rgb,1,width);
}
// Uniform columns. Heights and baseline are absolute logical y coordinates.
// A single column takes one horizontal sample even across a steep transition.
static inline void ct_plot(CTCanvas *b,double x,double step,const float *y,size_t n,
                           double base,unsigned rgb,double width,double shade) {
    if (!(step>0 && width>0)) return;
    for (size_t i=0;i<n;i++) {
        double mid=y[i],l=i ? (y[i-1]+mid)*.5 : mid,r=i+1<n ? (y[i+1]+mid)*.5 : mid;
        double top=fmin(mid,fmin(l,r))-width*.5,low=fmax(mid,fmax(l,r))+width*.5;
        double left=x+i*step;
        CTRect fill={left,fmin(mid,base),step,fabs(mid-base)},line={left,top,step,low-top};
        if (shade>0) ct_panel(b,fill,0,rgb,shade,0);
        ct_panel(b,line,0,rgb,1,0);
    }
}
static inline void ct_selection(CTCanvas *b,CTRect r) {
    ct_panel(b,r,2,b->ink.accent,.13,0);
    ct_panel(b,r,2,b->ink.accent,1,1);
}
static inline void ct_note(CTCanvas *b,CTRect r,unsigned color,double opacity,int selected) {
    ct_panel(b,r,3.5,color,opacity,0);
    if (selected) ct_panel(b,r,3.5,b->ink.text,1,1.4);
}
static inline void ct_node(CTCanvas *b,CTPoint p,double radius,int selected) {
    CTRect r={p.x-radius,p.y-radius,2*radius,2*radius};
    ct_panel(b,r,radius,selected ? b->ink.selected : b->ink.accent,1,0);
    ct_panel(b,r,radius,b->ink.background,.95,1.4);
}
static inline void ct_tick(CTCanvas *b,CTRect r,double x,int major) {
    if (x<r.x || x>=r.x+r.w) return;
    CTPoint a={x,r.y},z={x,r.y+r.h};
    ct_stroke(b,a,z,major ? b->ink.major : b->ink.line,1,1);
}
// Pass vertical=1 for a y axis. The tick runs across the supplied rectangle.
static inline void ct_tick_at(CTCanvas *b,CTRect r,CTAxis axis,double value,int vertical,int major) {
    double p=ct_map(axis,value);
    if (!vertical) { ct_tick(b,r,p,major); return; }
    if (p<r.y || p>=r.y+r.h) return;
    CTPoint a={r.x,p},z={r.x+r.w,p};
    ct_stroke(b,a,z,major ? b->ink.major : b->ink.line,1,1);
}
// Origin is the first vertical/horizontal grid intersection, in points.
// Skip invisible subdivisions. Never step by tiny or negative amounts.
static inline void ct_grid(CTCanvas *b,CTRect r,CTPoint origin,double dx,double dy) {
    if (dx*b->k>=1 && r.h>0) {
        double x=origin.x+ceil((fmax(r.x,0)-origin.x)/dx)*dx;
        for (;x<fmin(r.x+r.w,b->w) && x+dx>x;x+=dx) ct_tick(b,r,x,0);
    }
    if (dy*b->k>=1 && r.w>0) {
        double y=origin.y+ceil((fmax(r.y,0)-origin.y)/dy)*dy;
        for (;y<fmin(r.y+r.h,b->h) && y+dy>y;y+=dy) {
            CTPoint a={r.x,y},z={r.x+r.w,y};
            ct_stroke(b,a,z,b->ink.line,1,1);
        }
    }
}
// Horizontal ruler. origin is a major tick. Every 'major' intervals draw a full tick.
static inline void ct_ruler(CTCanvas *b,CTRect r,double origin,double step,unsigned major) {
    if (!(step*b->k>=1 && r.h>0) || !major) return;
    double index=ceil((fmax(r.x,0)-origin)/step);
    for (double x=origin+index*step;x<fmin(r.x+r.w,b->w) && x+step>x;x+=step,index++) {
        int full=fmod(index,major)==0;
        CTRect tick={r.x,r.y+(full ? 0 : .58*r.h),r.w,full ? r.h : .42*r.h};
        ct_tick(b,tick,x,full);
    }
}

