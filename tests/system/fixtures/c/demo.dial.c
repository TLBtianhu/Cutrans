#include "Cutrans.h"
#include <string.h>
extern double dial_scale(double value,double factor);
static double field(CT *c,CTV v,const char *key) { return c->number(c->get(v,key)); }
CTV ct_render(CT *c,CTV v) {
    double a=field(c,v,"amount");
    int pct=strcmp(c->text(c->get(c->request,"unit")),"percent")==0;
    CTV out=c->object(c);
    c->put(c,out,"fraction",c->num(c,a));
    c->put(c,out,"reading",c->num(c,dial_scale(a,pct?100:1)));
    return out;
}
CTV ct_action(CT *c,const char *name,CTV v,CTV args) {
    double a;
    if (!strcmp(name,"set")) a=field(c,args,"value");
    else return c->fail(c,"未知动作");
    CTV next=c->clone(c,v);
    c->put(c,next,"amount",c->num(c,a));
    return next;
}
static CTV paint(CT *c,CTV input,int guides) {
    size_t w=field(c,c->request,"width"),h=field(c,c->request,"height");
    size_t edge=w*field(c,input,"fraction");
    void *bytes;
    CTV out=c->buffer(c,w*h*4,&bytes);
    uint8_t *p=bytes;
    for (size_t i=0;i<w*h;++i) {
        if (guides && i%w==w/2) { *p++=255; *p++=216; *p++=99; *p++=255; continue; }
        int on=i%w<edge;
        *p++=on?22:33; *p++=on?188:42; *p++=on?153:58; *p++=255;
    }
    return out;
}
CTV ct_play(CT *c,CTV projection) { return paint(c,projection,0); }
CTV ct_draw(CT *c,CTV values,CTV view) {
    CTV projection=c->preview(c);
    if (!projection) return NULL;
    return paint(c,projection,field(c,view,"guides"));
}
CTV ct_interact(CT *c,CTV values,CTV view,CTV event,CTV gesture) {
    CTV reply=c->object(c);
    if (!strcmp(c->text(c->get(event,"phase")),"down")) {
        gesture=c->object(c);
        c->put(c,gesture,"span",c->get(event,"width"));
        c->put(c,reply,"gesture",gesture);
    }
    double span=field(c,gesture,"span");
    if (span<=0) return c->fail(c,"缺少按下时的画幅");
    CTV next=c->clone(c,values);
    c->put(c,next,"amount",c->num(c,field(c,event,"x")/span));
    c->put(c,reply,"values",next);
    return reply;
}
