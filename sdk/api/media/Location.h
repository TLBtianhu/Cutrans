// Optional conventions for media plugins. Other formats define their own
// positions and can use ct_location_hit without including this header.
#pragma once
#include "../Cutrans.h"
#include <limits.h>

static inline int ct_media_extent(CT *c, CTV v) {
    if (c->kind(v)!=CT_NUMBER) return 0;
    double n=c->number(v);
    return n>=1 && n<=INT_MAX && (int)n==n;
}

static inline int ct_media_seconds(CT *c, CTV v) {
    return c->kind(v)==CT_NUMBER && c->number(v)>=-1e9 && c->number(v)<=1e9;
}

// A seek can replace just the playhead. On a return, keep the original
// sampling conventions when they were omitted from the new position.
static inline CTV ct_media_context(CT *c, const char *key) {
    CTV v=c->get(c->get(c->request,"position"),key);
    if (v || !c->number(c->get(c->request,"reverse"))) return v;
    return c->get(c->get(c->request,"anchor"),key);
}

// Validate before converting coordinates to integer indices. A missing
// time means the start of this plugin's timeline. Coordinates are optional
// but a pixel, when specified, must be in a complete, positive raster.
static inline CTV ct_media_position(CT *c) {
    CTV p=c->get(c->request,"position");
    if (c->kind(p)!=CT_OBJECT) return NULL;
    CTV t=c->get(p,"t"), rate=ct_media_context(c,"rate"), signal=ct_media_context(c,"signal");
    CTV a=c->get(c->get(c->request,"anchor"),"t");
    if ((t && !ct_media_seconds(c,t)) || (a && !ct_media_seconds(c,a))) return NULL;
    if (rate && !ct_media_extent(c,rate)) return NULL;
    if (signal) {
        const char *s=c->text(signal);
        if (!s || (strcmp(s,"image") && strcmp(s,"audio"))) return NULL;
    }
    CTV x=c->get(p,"x"), y=c->get(p,"y"), w=c->get(p,"width"), h=c->get(p,"height");
    if (x || y || w || h) {
        if (!ct_media_extent(c,w) || !ct_media_extent(c,h)) return NULL;
        if (c->kind(x)!=CT_NUMBER || c->kind(y)!=CT_NUMBER) return NULL;
        if (!(c->number(x)>=0 && c->number(x)<c->number(w) &&
              c->number(y)>=0 && c->number(y)<c->number(h))) return NULL;
    }
    if ((signal && !c->get(p,"signal")) || (rate && !c->get(p,"rate"))) {
        CTV q=c->clone(c,p);
        if (!q) return NULL;
        if (signal) c->put(c,q,"signal",signal);
        if (rate) c->put(c,q,"rate",rate);
        return q;
    }
    return p;
}

// Propagate the sampling conventions only. A point is mapped explicitly
// since the two sides of the reference might not use the same raster.
static inline CTV ct_media_time(CT *c, double t) {
    if (!(t>=-1e9 && t<=1e9)) return NULL;
    CTV p=c->object(c), time=c->num(c,t);
    if (!p || !time) return NULL;
    c->put(c,p,"t",time);
    CTV signal=ct_media_context(c,"signal"), rate=ct_media_context(c,"rate");
    if (signal) c->put(c,p,"signal",signal);
    if (rate) c->put(c,p,"rate",rate);
    return ct_location_hit(c,p);
}

// Use this for a hold/freeze with a half-open inverse interval. An anchor
// inside the interval picks the original occurrence. Otherwise the caller
// must choose this candidate explicitly, even when there are no others.
static inline CTV ct_media_interval(CT *c, double first, double until) {
    if (!(first>=-1e9 && until<=1e9 && first<until)) return NULL;
    CTV anchor=c->get(c->get(c->request,"anchor"),"t");
    if (ct_media_seconds(c,anchor) && c->number(anchor)>=first && c->number(anchor)<until)
        return ct_media_time(c,c->number(anchor));
    CTV hit=ct_media_time(c,first), end=c->num(c,until), confirm=c->boolean(c,1);
    if (!hit || !end || !confirm) return NULL;
    c->put(c,c->get(hit,"position"),"until",end);
    c->put(c,hit,"confirm",confirm);
    return hit;
}

static inline int ct_media_point(CT *c, CTV hit, double x, double y) {
    CTV p=c->get(hit,"position"), from=c->get(c->request,"position");
    CTV w=c->get(from,"width"), h=c->get(from,"height");
    if (!p || !ct_media_extent(c,w) || !ct_media_extent(c,h) ||
        !(x>=0 && x<c->number(w) && y>=0 && y<c->number(h))) return 0;
    CTV px=c->num(c,x), py=c->num(c,y);
    if (!px || !py) return 0;
    c->put(c,p,"x",px);
    c->put(c,p,"y",py);
    c->put(c,p,"width",w);
    c->put(c,p,"height",h);
    return 1;
}
