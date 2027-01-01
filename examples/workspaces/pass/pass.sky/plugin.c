#include "Cutrans.h"

// The sky darkens towards the zenith. The sun sets over eight seconds.
CTV ct_render(CT *c, CTV v) {
    int w=c->number(c->get(c->request,"width")), h=c->number(c->get(c->request,"height"));
    double t=c->number(c->get(c->request,"t"));
    double x0=w*c->number(c->get(v,"sun"));
    double y0=h*(.24+.06*(t>8 ? 8 : t<0 ? 0 : t));
    double r=h*c->number(c->get(v,"radius"));
    void *pixels;
    CTV frame=c->buffer(c,4ull*w*h,&pixels);
    if (!frame) return NULL;
    uint8_t *out=pixels;
    for (int y=0;y<h;y++) {
        double u=(y+.5)/h;
        for (int x=0;x<w;x++,out+=4) {
            double a=x+.5-x0,b=y+.5-y0;
            int disk=a*a+b*b<=r*r;
            out[0]=disk ? 255 : 145+106*u;
            out[1]=disk ? 237 : 53+128*u;
            out[2]=disk ? 175 : 91+24*u;
            out[3]=255;
        }
    }
    return frame;
}
