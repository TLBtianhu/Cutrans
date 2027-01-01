#include "Canvas.h"
#include "prism.c"

static double field(CT *c, CTV obj, const char *name) {
    return c->number(c->get(obj,name));
}

static Point top(CT *c, CTV v) {
    return (Point){field(c,v,"x"),field(c,v,"y")};
}

typedef struct { double dx,dy,s; } Fit;
static Fit fit(double w, double h) {
    double s=fmin(w/PW,h/PH);
    return (Fit){(w-PW*s)/2,(h-PH*s)/2,s};
}

CTV ct_render(CT *c, CTV v) {
    size_t w=field(c,c->request,"width"), h=field(c,c->request,"height");
    if (!w || !h || w>INT32_MAX/4/h) return c->fail(c,"画幅超出范围");
    void *memory=NULL;
    CTV plate=c->buffer(c,sizeof(Plate),&memory);
    if (!plate || !memory) return NULL;
    Plate *photo=memory;
    exposure(*photo,top(c,v));
    if (w==PW && h==PH) return plate;
    CTV out=c->buffer(c,w*h*4,&memory);
    if (!out || !memory) return NULL;
    uint8_t *pixels=memory;
    Fit f=fit(w,h);
    for (size_t y=0;y<h;y++) for (size_t x=0;x<w;x++) {
        double u=(x+.5-f.dx)/f.s, t=(y+.5-f.dy)/f.s;
        if (u<0 || t<0 || u>=PW || t>=PH) continue;
        uint8_t *dest=pixels+4*(y*w+x);
        memcpy(dest,(*photo)[(int)t][(int)u],4);
        // Preserve subpixel beams when shrinking the plate.
        if (f.s>=1) continue;
        int x0=fmax(0,ceil(u-.5/f.s-.5)), x1=fmin(PW,ceil(u+.5/f.s-.5));
        int y0=fmax(0,ceil(t-.5/f.s-.5)), y1=fmin(PH,ceil(t+.5/f.s-.5));
        for (int i=y0;i<y1;i++) for (int j=x0;j<x1;j++) for (int k=0;k<3;k++)
            if ((*photo)[i][j][k]>dest[k]) dest[k]=(*photo)[i][j][k];
    }
    return out;
}

static CTPoint handle(Fit f, Point p) {
    return (CTPoint){f.dx+p.x*f.s,f.dy+p.y*f.s};
}

CTV ct_draw(CT *c, CTV v, CTV view) {
    CTCanvas b;
    if (!ct_canvas(c,&b)) return NULL;
    size_t bytes=0;
    const uint8_t *rgba=c->data(c->preview(c),&bytes);
    if (!rgba || bytes!=4*b.width*b.height) return NULL;
    for (size_t i=0;i<bytes;i+=4)
        if (rgba[i+3]) memcpy(b.pixels+i,rgba+i,4);
    Fit f=fit(b.w,b.h);
    CTPoint center=handle(f,top(c,v));
    if (field(c,view,"ruler")) {
        CTRect band={f.dx,f.dy+PH*f.s-10,PW*f.s,10};
        ct_panel(&b,band,0,b.ink.background,1,0);
        ct_ruler(&b,band,f.dx,10*f.s,5);
        ct_stroke(&b,(CTPoint){center.x,band.y},(CTPoint){center.x,band.y+10},b.ink.selected,1,2);
    }
    ct_node(&b,center,6,1);
    return b.image;
}

CTV ct_interact(CT *c, CTV v, CTV view, CTV event, CTV gesture) {
    (void)view;
    double k=ct_scale(c);
    Fit f=fit(field(c,c->request,"width")/k,field(c,c->request,"height")/k);
    CTPoint p=ct_point(c,event);
    CTV out=c->object(c);
    if (!out) return NULL;
    if (!strcmp(c->text(c->get(event,"phase")),"down")) {
        CTPoint center=handle(f,top(c,v));
        if (!ct_hit_node(p,center,10)) return out;
        CTV g=c->object(c);
        if (!g) return NULL;
        c->put(c,g,"dx",c->num(c,p.x-center.x));
        c->put(c,g,"dy",c->num(c,p.y-center.y));
        c->put(c,out,"gesture",g);
    } else if (c->get(gesture,"dx")) {
        double x=round((p.x-field(c,gesture,"dx")-f.dx)/f.s);
        double y=round((p.y-field(c,gesture,"dy")-f.dy)/f.s);
        CTV copy=c->clone(c,v);
        if (!copy) return NULL;
        c->put(c,copy,"x",c->num(c,fmax(150,fmin(330,x))));
        c->put(c,copy,"y",c->num(c,fmax(15,fmin(120,y))));
        c->put(c,out,"values",copy);
    }
    return out;
}
