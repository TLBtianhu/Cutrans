// Public ct.layers API. See ../Layers.md for the wire format and examples.
#pragma once
#include "Cutrans.h"
#include "media/Region.h"
#include <stdlib.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef enum {
    CT_LAYER_NORMAL, CT_LAYER_MULTIPLY, CT_LAYER_SCREEN, CT_LAYER_OVERLAY,
    CT_LAYER_DARKEN, CT_LAYER_LIGHTEN, CT_LAYER_DIFFERENCE, CT_LAYER_EXCLUSION,
    CT_LAYER_ADD, CT_LAYER_SUBTRACT, CT_LAYER_HARD_LIGHT, CT_LAYER_SOFT_LIGHT
} CTLayerBlend;
typedef struct {
    double opacity;
    int visible, clip, dependency;
    CTLayerBlend blend;
} CTLayerStyle;

// Pure operations in ct.layers. All buffers are tightly packed. The caller
// owns them. Initialize dst (4*count bytes) and previous (count bytes) to zero
// once, then merge bottom to top. dependency updates only previous.
int ct_layers_blend(const char *name, CTLayerBlend *out);
void ct_layers_over(uint8_t *dst, const uint8_t *src, uint8_t alpha);
int ct_layers_merge(uint8_t *dst, uint8_t *previous, const uint8_t *pixels,
                    const uint8_t *mask, size_t count, CTLayerStyle style);
int ct_layers_crop8(const uint8_t *src, int width, int height, int channels,
                    CTRegion region, uint8_t *dst);

// These inline helpers run in the calling plugin. They do not read upstream,
// retain borrowed pointers or write to their inputs.
// Explicit upstream request. NULL keys or region select all or full frame,
// even for a caller whose own request specifies a subset.
static inline CTV ct_layers_request(CT *c, CTV keys, const CTRegion *region) {
    CTV q=c->object(c);
    if (!q || !c->request) return NULL;
    const char *fields[]={"t","width","height"};
    for (size_t i=0; i<sizeof fields/sizeof fields[0]; ++i)
        c->put(c,q,fields[i],c->get(c->request,fields[i]));
    if (!keys) keys=c->array(c);
    if (!keys) return NULL;
    c->put(c,q,"layerKeys",keys);
    if (region) {
        CTV area=ct_region_rect(c,*region);
        if (!area) return NULL;
        c->put(c,q,"region",area);
    }
    return q;
}

// A style request retains the time, layer selection and clipping chain.
// A 1x1 region is still a real pixel read, e.g. for hit testing.
static inline CTV ct_layers_style_request(CT *c, CTV keys) {
    CTV q=ct_layers_request(c,keys,NULL);
    CTV flag=c->boolean(c,1);
    if (!q || !flag) return NULL;
    c->put(c,q,"styleOnly",flag);
    return q;
}

static inline int ct_layers_style_only(CT *c, CTV value) {
    return c->number(c->get(value,"styleOnly"))!=0;
}

static inline int ct_layers_style(CT *c, CTV layer, CTLayerStyle *out) {
    CTV opacity=c->get(layer,"opacity"), visible=c->get(layer,"visible");
    CTV clip=c->get(layer,"clip"), dep=c->get(layer,"dependency"), blend=c->get(layer,"blend");
    if (!out || c->kind(layer)!=CT_OBJECT || (opacity && c->kind(opacity)!=CT_NUMBER) ||
        (visible && c->kind(visible)!=CT_BOOL) || (clip && c->kind(clip)!=CT_BOOL) ||
        (dep && c->kind(dep)!=CT_BOOL)) return 0;
    out->opacity=opacity ? c->number(opacity) : 1;
    out->visible=!visible || c->number(visible)!=0;
    out->clip=c->number(clip)!=0;
    out->dependency=c->number(dep)!=0;
    out->blend=CT_LAYER_NORMAL;
    return out->opacity>=0 && out->opacity<=1 &&
           (!blend || ct_layers_blend(c->text(blend),&out->blend));
}

// Outside a style request, a nonempty key list explicitly requests raw
// data, even if the selected layer contributes no color.
static inline int ct_layers_wants_pixels(CT *c, CTV request, CTLayerStyle style) {
    if (ct_layers_style_only(c,request)) return 0;
    return (style.visible && style.opacity>0) ||
           (!style.dependency && c->count(c->get(request,"layerKeys"))>0);
}

// Build only metadata for the selected rows and their clipping chains.
// rows is the producer's identity array. Fill pixels and mask after planning.
static inline CTV ct_layers_begin(CT *c, CTV rows, CTV request) {
    CTRegion r;
    if (!ct_region(c,request,&r)) return c->fail(c,"ct.layers 请求区域超出画布或尺寸无效");
    CTV keys=c->get(request,"layerKeys");
    if (c->kind(rows)!=CT_ARRAY || (keys && c->kind(keys)!=CT_ARRAY))
        return c->fail(c,"ct.layers 需要图层数组和图层键数组");
    CTV result=c->object(c), layers=c->array(c), area=ct_region_rect(c,r);
    if (!result || !layers || !area) return NULL;
    c->put(c,result,"width",c->get(request,"width"));
    c->put(c,result,"height",c->get(request,"height"));
    c->put(c,result,"region",area);
    c->put(c,result,"layers",layers);
    if (ct_layers_style_only(c,request)) c->put(c,result,"styleOnly",c->get(request,"styleOnly"));
    size_t n=c->count(rows), count=c->count(keys);
    enum { selected=1, dependency=2 };
    uint8_t *need=(uint8_t *)calloc(n ? n : 1,1);
    if (!need) return c->fail(c,"ct.layers 无法分配图层选择表");
    if (!count) memset(need,selected,n);
    for (size_t i=0; i<count; ++i) {
        ptrdiff_t at=ct_index(c,rows,c->at(keys,i));
        if (at<0) {
            free(need);
            return c->fail(c,"ct.layers 请求了不存在的图层键");
        }
        need[at]=selected;
    }
    for (size_t i=n; i>1; --i) {
        if (!need[i-1] || need[i-2]) continue;
        CTV row=c->at(rows,i-1);
        if (!c->number(c->get(row,"clip"))) continue;
        // A hidden row breaks the clipping chain but stays in the result so
        // the next layer cannot accidentally use an earlier selected layer.
        CTV visible=c->get(row,"visible"), opacity=c->get(row,"opacity");
        if ((visible && !c->number(visible)) || (opacity && !c->number(opacity))) continue;
        need[i-2]=dependency;
    }
    for (size_t i=0; i<n; ++i) {
        if (!need[i]) continue;
        CTV row=c->at(rows,i), key=c->get(row,"$id"), name=c->get(row,"name"), item=c->object(c);
        if (!item) { free(need); return NULL; }
        if (!c->text(key) || (name && !c->text(name))) {
            free(need);
            return c->fail(c,"ct.layers 图层缺少键或名称无效");
        }
        c->put(c,item,"$id",key);
        c->put(c,item,"name",name ? name : key);
        const char *fields[]={"visible","opacity","clip","blend","parent"};
        for (size_t j=0; j<sizeof fields/sizeof fields[0]; ++j) {
            CTV v=c->get(row,fields[j]);
            if (v) c->put(c,item,fields[j],v);
        }
        if (need[i]==dependency) c->put(c,item,"dependency",c->boolean(c,1));
        c->append(c,layers,item);
    }
    free(need);
    return result;
}

// For a published identity array whose rows already contain their final style.
// Keep just the requested rows in source order unless a visible clip needs
// its actual neighbour, which might not be named in the request.
static inline CTV ct_layers_select(CT *c, const char *path, CTV rows, CTV request) {
    CTV keys=c->get(request,"layerKeys");
    if (!c->count(keys)) return ct_layers_begin(c,rows,request);
    CTV query=c->object(c), subset=c->array(c);
    if (!query || !subset) return NULL;
    c->put(c,query,"keys",keys);
    CTV ids=c->selectKeys(c,path,query);
    if (c->kind(ids)!=CT_ARRAY) return c->fail(c,"ct.layers 图层选择无效");
    for (size_t i=0; i<c->count(ids); ++i) {
        CTV row=c->byKey(rows,c->text(c->at(ids,i)));
        if (!row) return c->fail(c,"ct.layers 请求了不存在的图层键");
        if (c->number(c->get(row,"clip"))) {
            CTV visible=c->get(row,"visible"), opacity=c->get(row,"opacity");
            if ((!visible || c->number(visible)) && (!opacity || c->number(opacity)>0))
                return ct_layers_begin(c,rows,request);
        }
        c->append(c,subset,row);
    }
    // begin also checks that the query did not silently drop an unknown key.
    return ct_layers_begin(c,subset,request);
}

// Crop a full-sized RGBA8 or A8 plane. For the full frame, reuse the input.
static inline CTV ct_layers_crop(CT *c, CTV projection, CTV full, int channels) {
    CTRegion r;
    if (!ct_region(c,projection,&r) || (channels!=1 && channels!=4))
        return c->fail(c,"ct.layers 裁切需要有效区域和 RGBA8 或 A8");
    int w=(int)c->number(c->get(projection,"width")), h=(int)c->number(c->get(projection,"height"));
    size_t bytes=0;
    const uint8_t *src=(const uint8_t *)c->data(full,&bytes);
    if (!src || bytes!=(size_t)w*h*channels) return c->fail(c,"ct.layers 原图字节数不符");
    if (w==r.width && h==r.height) return full;
    void *dst=NULL;
    CTV buf=c->buffer(c,(size_t)r.width*r.height*channels,&dst);
    if (!buf || !dst) return NULL;
    if (!ct_layers_crop8(src,w,h,channels,r,(uint8_t *)dst)) return c->fail(c,"ct.layers 裁切失败");
    return buf;
}

// Validate both planes before accessing them. Missing pixels mean transparent.
static inline int ct_layers_data(CT *c, CTV layer, size_t count,
                                 const uint8_t **pixels, const uint8_t **mask) {
    if (!pixels || !mask || count>SIZE_MAX/4 || c->kind(layer)!=CT_OBJECT) return 0;
    CTV rgba=c->get(layer,"pixels"), a=c->get(layer,"mask");
    size_t n=0, m=0;
    *pixels=(const uint8_t *)c->data(rgba,&n);
    *mask=(const uint8_t *)c->data(a,&m);
    return (!rgba || (*pixels && n==4*count)) && (!a || (*mask && m==count));
}

static inline CTV ct_layers_composite(CT *c, CTV projection, int full) {
    CTRegion r;
    if (ct_layers_style_only(c,projection)) return c->fail(c,"ct.layers 只有样式，合成图像请重新请求像素");
    CTV layers=c->get(projection,"layers");
    if (c->kind(layers)!=CT_ARRAY || !ct_region(c,projection,&r) ||
        c->number(c->get(projection,"width"))!=c->number(c->get(c->request,"width")) ||
        c->number(c->get(projection,"height"))!=c->number(c->get(c->request,"height")))
        return c->fail(c,"ct.layers 投影格式或画布尺寸与请求不符");
    int w=full ? (int)c->number(c->get(projection,"width")) : r.width;
    int h=full ? (int)c->number(c->get(projection,"height")) : r.height;
    size_t count=(size_t)r.width*r.height;
    void *buffer=NULL;
    CTV result=c->buffer(c,(size_t)w*h*4,&buffer);
    if (!result || !buffer) return NULL;
    uint8_t *dst=(uint8_t *)buffer;
    if (full) dst+=4*((size_t)r.y*w+r.x);
    uint8_t *previous=(uint8_t *)calloc(count,1);
    if (!previous) return c->fail(c,"ct.layers 无法分配裁剪遮罩");
    for (size_t i=0; i<c->count(layers); ++i) {
        CTV layer=c->at(layers,i);
        const uint8_t *pixels, *mask;
        CTLayerStyle style;
        if (!ct_layers_style(c,layer,&style) || !ct_layers_data(c,layer,count,&pixels,&mask)) {
            free(previous);
            return c->fail(c,"ct.layers 图层混合参数或像素、遮罩长度无效");
        }
        size_t run=w==r.width ? count : (size_t)r.width;
        for (size_t at=0; at<count; at+=run) {
            uint8_t *row=dst+4*(at/r.width)*w;
            if (!ct_layers_merge(row,previous+at,pixels ? pixels+4*at : NULL,
                                 mask ? mask+at : NULL,run,style)) {
                free(previous);
                return c->fail(c,"ct.layers 混合参数无效");
            }
        }
    }
    free(previous);
    return result;
}

static inline CTV ct_layers_picture(CT *c, CTV projection) {
    return ct_layers_composite(c,projection,1);
}
static inline CTV ct_layers_tile(CT *c, CTV projection) {
    return ct_layers_composite(c,projection,0);
}

#ifdef __cplusplus
}
#endif
