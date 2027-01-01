#include "Cutrans.h"
#include <math.h>

typedef struct { double r,g,b; } Color;
static double clamp(double t) { return fmin(1,fmax(0,t)); }
static Color mix(Color a, Color b, double t) {
    t = clamp(t);
    return (Color){a.r+(b.r-a.r)*t, a.g+(b.g-a.g)*t, a.b+(b.b-a.b)*t};
}
static double noise(uint32_t x, uint32_t y) {
    uint32_t q = x * 2531011u + y * 214013u;
    q = (q ^ (q >> 16)) * 0x7feb352d;
    q = (q ^ (q >> 15)) * 0x846ca68b;
    return (q ^ (q >> 16)) / 4294967296.;
}
static uint8_t channel(double v) {return (uint8_t)fmin(255,fmax(0,v));}

CTV ct_render(CT *c, CTV values) {
    const size_t w = c->number(c->get(c->request,"width"));
    const size_t h = c->number(c->get(c->request,"height"));
    if (!w || !h || h > SIZE_MAX/4/w) return c->fail(c,"Invalid image size");
    uint8_t *p;
    CTV frame = c->buffer(c,w*h*4,(void**)&p);
    if (!frame || !p) return NULL;
    const double sx = .636, horizon = .607;
    const double sy = horizon - c->number(c->get(values,"sun"))*.0042;
    const double warmth = c->number(c->get(values,"warmth"))*.01;
    const Color sky = mix((Color){36,77,133},(Color){114,66,118},warmth);
    const Color glow = mix((Color){245,199,161},(Color){255,138,83},warmth);
    const Color deep = mix((Color){22,63,94},(Color){64,49,82},warmth);
    const Color sun = {255,248,200};
    for (size_t j=0;j<h;j++) {
        const double y = (j+.5)/h;
        double depth = (y-horizon)/(1-horizon);
        const double d = y-sy;
        double ripple = noise(311,j);
        for (size_t i=0;i<w;i++) {
            double x = (i+.5)/w, dx = (x-sx)*w/h;
            double r = sqrt(dx*dx+d*d);
            Color k = mix(sky, glow, pow(clamp(y/horizon), .88));
            k = mix(k, sun, .52*exp(-r*4.3));
            k = mix(k, sun, (.086-r)*h+.5);
            if (depth >= 0) {
                double u = dx + (.025+depth*.085)*(ripple-.5);
                double streak = pow(noise(i/18,j),3.)*.35 + ripple*.65;
                k = mix(mix(glow,deep,.42),deep,sqrt(depth)+.15*streak);
                k = mix(k,glow,.22*streak+.64*exp(-fabs(u)*8));
                k = mix(k,sun,(.25+.84*streak)*(1.38-depth)*clamp(1.7-fabs(u)*13));
                if (streak>.79 && fabs(u)<.13) k=mix(k,sun,.64);
            }
            double rough = .004*sin(119*x)+.002*sin(315*x)+noise(i,7)*.002;
            for (int layer=0; layer<4; layer++) {
                double t=layer/3.;
                double coast = horizon+.018*layer+.14*t*t;
                double u = (layer%2 ? 1-x : x);
                double rise = (.22+.17*t) - u*(.42+.48*t)
                    + .028*sin(18*x+layer)+.014*cos(37*x-1.8*layer)+rough;
                if (y<coast && y>coast-rise)
                    k=mix(mix(deep,glow,.4), (Color){13,27,47}, .12+t*.83);
            }
            double grain = (noise(i,j)-.5)*7;
            *p++=channel(k.r+grain); *p++=channel(k.g+grain);
            *p++=channel(k.b+grain); *p++=255;
        }
    }
    return frame;
}
