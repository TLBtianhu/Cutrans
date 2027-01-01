// Public pixel-window helpers for ct.image, ct.video, ct.av and ct.layers.
// Coordinates and dimensions refer to the full output raster. See ../Video.md.
#pragma once
#include "Cutrans.h"
#include <limits.h>

typedef struct { int x, y, width, height; } CTRegion;
typedef struct { const uint8_t *pixels; size_t stride; } CTImageView;

// Missing/zero extents extend to the right/bottom edge. Never clamp a bad
// rectangle: the consumer must know exactly which pixels were delivered.
static inline int ct_region(CT *c, CTV request, CTRegion *out) {
    CTV area=c->get(request,"region");
    if (!out || (area && c->kind(area)!=CT_OBJECT)) return 0;
    const char *keys[]={"width","height","x","y","width","height"};
    int n[6]={0};
    for (int i=0;i<6;++i) {
        CTV v=c->get(i<2 ? request : area,keys[i]);
        if (!v && i>=2) continue;
        if (c->kind(v)!=CT_NUMBER) return 0;
        double a=c->number(v);
        if (!(a>=0 && a<=INT_MAX) || (int)a!=a) return 0;
        n[i]=(int)a;
    }
    int w=n[0]-n[2], h=n[1]-n[3];
    if (w<=0 || h<=0 || n[4]>w || n[5]>h) return 0;
    *out=(CTRegion){n[2],n[3],n[4] ? n[4] : w,n[5] ? n[5] : h};
    return 1;
}

static inline CTV ct_region_rect(CT *c, CTRegion r) {
    CTV area=c->object(c);
    if (!area) return NULL;
    c->put(c,area,"x",c->num(c,r.x));
    c->put(c,area,"y",c->num(c,r.y));
    c->put(c,area,"width",c->num(c,r.width));
    c->put(c,area,"height",c->num(c,r.height));
    return area;
}

// Pass the request sent upstream, and only its image component. The borrowed
// view starts at the requested top-left pixel in either allowed delivery layout.
static inline int ct_region_view(CT *c, CTV request, CTV image, CTImageView *out) {
    CTRegion r;
    if (!out || !ct_region(c,request,&r)) return 0;
    size_t n=0,w=(size_t)c->number(c->get(request,"width")), h=(size_t)c->number(c->get(request,"height"));
    const uint8_t *data=(const uint8_t *)c->data(image,&n);
    if (!data || w>SIZE_MAX/4/h) return 0;
    if (n==(size_t)r.width*r.height*4)
        *out=(CTImageView){data,(size_t)r.width*4};
    else if (n==w*h*4)
        *out=(CTImageView){data+4*((size_t)r.y*w+r.x),w*4};
    else return 0;
    return 1;
}

// Only copy rows if the producer delivered a larger frame.
static inline CTV ct_region_crop(CT *c, CTV request, CTV image) {
    CTRegion r;
    CTImageView view;
    if (!ct_region(c,request,&r) || !ct_region_view(c,request,image,&view))
        return c->fail(c,"区域或 RGBA 图像长度无效");
    size_t row=(size_t)r.width*4, n=row*r.height, actual=0;
    c->data(image,&actual);
    if (n==actual) return image;
    void *dst=NULL;
    CTV result=c->buffer(c,n,&dst);
    if (!result || !dst) return NULL;
    for (int i=0;i<r.height;++i)
        memcpy((uint8_t *)dst+i*row,view.pixels+i*view.stride,row);
    return result;
}
