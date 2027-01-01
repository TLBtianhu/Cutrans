#include "Canvas.h"

static double num(CT *c, CTV v, const char *key) {
    return c->number(c->get(v,key));
}

typedef struct { CTPoint a, control, b; } Route;

static Route route(CT *c, CTV v, CTCanvas *b) {
    return (Route){{.12*b->w,.7*b->h},
                   {num(c,v,"east")*b->w,num(c,v,"south")*b->h},
                   {.88*b->w,.3*b->h}};
}

static CTPoint sample(Route r, double u) {
    double a=(1-u)*(1-u), k=2*(1-u)*u, b=u*u;
    return (CTPoint){r.a.x*a+r.control.x*k+r.b.x*b,r.a.y*a+r.control.y*k+r.b.y*b};
}

static void dot(CTCanvas *b, CTPoint p, double radius, unsigned color) {
    ct_panel(b,(CTRect){p.x-radius,p.y-radius,2*radius,2*radius},radius,color,1,0);
}

// A stylised bathymetric chart. Each group of nested outlines shares a centre.
static void island(CTCanvas *b, double x, double y, double size, double phase) {
    const unsigned shades[]={0x124b5a,0x186373,0x247783,0x79b5a4,0xf4dc9f,0x72a582,0x466e61};
    const double radii[]={1.66,1.38,1.16,1.03,1,.9,.6};
    double unit=size*b->h;
    for (int layer=0; layer<7; layer++) {
        CTPoint last={0};
        for (int i=0;i<=100;i++) {
            double a=i*6.28318530718/100, f=1+.11*sin(3*a+phase)+.06*cos(7*a-phase);
            double r=unit*radii[layer]*f;
            CTPoint p={x*b->w+1.4*r*cos(a),y*b->h+r*sin(a)};
            if (i) ct_stroke(b,last,p,shades[layer],1,fmax(1,unit*.021));
            last=p;
        }
    }
    dot(b,(CTPoint){x*b->w,y*b->h},unit*.31,0x608e78);
}

static void port(CTCanvas *b, CTPoint p, double u) {
    dot(b,p,10*u,0x093743);
    dot(b,p,7*u,0xf4eccf);
    dot(b,p,4*u,0xe06840);
}

CTV ct_render(CT *c, CTV v) {
    size_t w=(size_t)num(c,c->request,"width"), h=(size_t)num(c,c->request,"height");
    if (!w || !h || w>INT32_MAX/4/h) return c->fail(c,"无效图幅");
    void *data=NULL;
    CTV out=c->buffer(c,w*h*4,&data);
    if (!data || !out) return NULL;
    // Image projection is independent of editor appearance and device scale.
    CTCanvas b={.w=w,.h=h,.k=1,.pixels=data,.width=w,.height=h};
    for (size_t i=0;i<w*h;i++) {
        uint8_t *p=b.pixels+4*i;
        p[0]=9; p[1]=51; p[2]=66; p[3]=255;
    }
    double u=fmax(.2,h/400.);
    for (int j=1;j<12;j++) {
        double x=w*(j/12.);
        ct_stroke(&b,(CTPoint){x,0},(CTPoint){x,h},0x89d5c8,.16,u);
    }
    for (int j=1;j<8;j++) {
        double y=h*(j/8.);
        ct_stroke(&b,(CTPoint){0,y},(CTPoint){w,y},0x89d5c8,.16,u);
    }
    island(&b,.07,.81,.22,3);
    island(&b,.91,.22,.17,2);
    island(&b,.59,.74,.22,4);
    island(&b,.51,.54,.042,1);
    island(&b,.38,.075,.086,2);
    Route r=route(c,v,&b);
    double progress=fmin(1,fmax(0,num(c,c->request,"t")/num(c,v,"duration")));
    CTPoint p=r.a;
    for (int i=1;i<=160;i++) {
        CTPoint q=sample(r,i/160.);
        if (i<=160*progress || i%5<3)
            ct_stroke(&b,p,q,i<=160*progress?0xff9956:0xffeed3,1,3*u);
        p=q;
    }
    port(&b,r.a,u);
    port(&b,r.b,u);
    CTPoint ship=sample(r,progress);
    dot(&b,ship,10*u,0xff9956);
    dot(&b,ship,5*u,0xfff6df);
    return out;
}

CTV ct_draw(CT *c, CTV v, CTV view) {
    CTCanvas b;
    if (!ct_canvas(c,&b)) return NULL;
    CTV frame=c->preview(c);
    if (!frame) return NULL;
    size_t bytes=0;
    const void *pixels=c->data(frame,&bytes);
    if (!pixels || bytes!=4*b.width*b.height) return c->fail(c,"投影尺寸不符");
    memcpy(b.pixels,pixels,bytes);
    Route r=route(c,v,&b);
    if (num(c,view,"guides")) {
        ct_stroke(&b,r.a,r.control,0x8ff4dd,.85,1.5);
        ct_stroke(&b,r.b,r.control,0x8ff4dd,.85,1.5);
    }
    dot(&b,r.control,12,0xfff9db);
    dot(&b,r.control,9,0xd94823);
    dot(&b,r.control,3,0xfff9db);
    return b.image;
}

CTV ct_interact(CT *c, CTV v, CTV view, CTV event, CTV gesture) {
    (void)view;
    CTV reply=c->object(c), next=c->clone(c,v);
    if (!reply || !next) return NULL;
    const char *phase=c->text(c->get(event,"phase"));
    if (phase && !strcmp(phase,"down")) {
        gesture=c->object(c);
        if (!gesture) return NULL;
        c->put(c,gesture,"width",c->get(event,"width"));
        c->put(c,gesture,"height",c->get(event,"height"));
        c->put(c,reply,"gesture",gesture);
    }
    double w=num(c,gesture,"width"), h=num(c,gesture,"height");
    if (!(w>0 && h>0)) return c->fail(c,"缺少开始拖动时的图幅");
    CTV east=c->num(c,num(c,event,"x")/w), south=c->num(c,num(c,event,"y")/h);
    if (!east || !south) return NULL;
    c->put(c,next,"east",east);
    c->put(c,next,"south",south);
    c->put(c,reply,"values",next);
    return reply;
}
