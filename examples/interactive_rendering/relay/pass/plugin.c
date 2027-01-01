#include "Cutrans.h"

CTV ct_render(CT *c, CTV values) {
    uint64_t source = c->number(c->get(values,"source"));
    return c->read(c,source,NULL);
}

CTV ct_draw(CT *c, CTV values, CTV view) {
    (void)values;
    CTV image=c->preview(c);
    double cursor=c->number(c->get(view,"cursor"));
    if (!image || cursor<0) return image;
    size_t w=c->number(c->get(c->request,"width"));
    size_t h=c->number(c->get(c->request,"height"));
    size_t bytes=0;
    const void *src=c->data(image,&bytes);
    if (!src || bytes!=4*w*h) return c->fail(c,"full frame required");
    void *out=NULL;
    CTV over=c->buffer(c,bytes,&out);
    if (!over || !out) return NULL;
    memcpy(out,src,bytes);
    size_t x=cursor>=1?w-1:(size_t)(cursor*w);
    for (size_t y=0;y<h;y++) memset((uint8_t *)out+4*(w*y+x),255,4);
    return over;
}

CTV ct_interact(CT *c, CTV values, CTV view, CTV event, CTV gesture) {
    (void)values; (void)gesture;
    CTV out=c->object(c), next=c->clone(c,view);
    double x=c->number(c->get(event,"x"));
    double w=c->number(c->get(event,"width"));
    c->put(c,next,"cursor",c->num(c,x/w));
    c->put(c,out,"view",next);
    return out;
}
