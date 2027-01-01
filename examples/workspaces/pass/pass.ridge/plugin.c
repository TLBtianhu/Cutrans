#include "Cutrans.h"

static double ridge(const double *points, double x) {
    int k=(int)(8*x);
    return points[k]+(points[k+1]-points[k])*(8*x-k);
}

CTV ct_render(CT *c, CTV v) {
    int w=c->number(c->get(c->request,"width")), h=c->number(c->get(c->request,"height"));
    CTV sky=c->read(c,(uint64_t)c->number(c->get(v,"sky")),NULL);
    if (!sky) return NULL;
    size_t len;
    const void *src=c->data(sky,&len);
    if (!src || len!=4ull*w*h) return c->fail(c,"invalid pass.frame dimensions");
    double level=1-c->number(c->get(v,"height"));
    int snow=c->number(c->get(v,"snow"))!=0;
    void *dest;
    CTV frame=c->buffer(c,len,&dest);
    if (!frame) return NULL;
    memcpy(dest,src,len);
    const double far[]={.02,-.08,-.24,-.03,.04,-.07,-.19,.01,-.1};
    const double near[]={-.08,.02,-.04,.07,.13,.09,.02,.05,-.06};
    const double base[]={.03,.11,.15,.22,.28,.21,.16,.09,.05};
    for (int x=0;x<w;x++) {
        double t=(x+.5)/w,a=level+ridge(far,t),b=level+ridge(near,t),d=level+ridge(base,t);
        for (int y=0;y<h;y++) {
            uint8_t *p=(uint8_t*)dest+4*((size_t)y*w+x);
            double u=(y+.5)/h;
            if (u>=d) { p[0]=24; p[1]=26; p[2]=48; }
            else if (u>=b) { p[0]=56; p[1]=45; p[2]=76; }
            else if (u>=a) {
                int ice=snow && u<level-.13+.015*((x*93/w)%3);
                p[0]=ice ? 255 : 105; p[1]=ice ? 214 : 62; p[2]=ice ? 186 : 93;
            }
        }
    }
    return frame;
}
