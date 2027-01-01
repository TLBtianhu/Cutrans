#include "Canvas.h"

static double get(CT *c, CTV o, const char *key) {
    return c->number(c->get(o, key));
}

static double clamp(double x, double a, double b) {
    return fmax(a, fmin(x, b));
}

static unsigned tint(unsigned a, unsigned b, double t) {
    unsigned rgb = 0;
    for (int i = 0; i < 24; i += 8) {
        double u = (a >> i) & 255, v = (b >> i) & 255;
        rgb |= (unsigned)(u + (v - u) * t + .5) << i;
    }
    return rgb;
}

// Fixed seed per print. No mutable state shared between observations.
static double sample(uint32_t i) {
    i = (i ^ (i >> 16)) * 0x7feb352dU;
    i = (i ^ (i >> 15)) * 0x846ca68bU;
    return (i ^ (i >> 16)) / 4294967296.;
}

static void line(CTCanvas *b, double x, double y, double w, double h,
                 unsigned rgb, double alpha) {
    ct_panel(b, (CTRect){x,y,w,h}, 0, rgb, alpha, 0);
}

// Each coastline is a strip between a piecewise-linear ridge and sea level.
static void ridge(CTCanvas *b, const CTPoint *p, int n, double sea, unsigned rgb) {
    int j = 1;
    for (size_t i = 0; i < b->width; ++i) {
        double x = (i + .5) / b->w;
        if (x < p[0].x || x >= p[n-1].x) continue;
        while (p[j].x < x) ++j;
        CTPoint a = p[j-1], z = p[j];
        double y = a.y + (z.y - a.y) * (x - a.x) / (z.x - a.x);
        line(b, i, y*b->h, 1, (sea-y)*b->h, rgb, 1);
    }
}

static void yacht(CTCanvas *b, double x, double y, double s) {
    // The mast meets the deck at the anchor. Sails bend in the same wind.
    unsigned navy = 0x142e42;
    line(b, x-.006*s, y-s, .012*s, s, navy, 1);
    for (size_t i = 0; i < b->height; ++i) {
        double t = (i+.5-y)/s;
        if (t >= -.97 && t < -.044) {
            double u = t+.97;
            line(b, x-.023*s, i, .012*s, 1, 0xff9458, 1);
            line(b, x+.014*s, i, u*(.48-.12*u)*s, 1, 0xffebbf, 1);
        }
        if (t >= -.84 && t < -.09) {
            double u = (t+.84)/.75;
            line(b, x-(.038+.336*u)*s, i, u*(.21+.1*u)*s, 1, 0xfff8db, 1);
        }
        if (t >= 0 && t < .075)
            line(b, x+s*(-.43+t), i, s*(.89-2.35*t), 1, navy, 1);
    }
    line(b, x-.06*s, y-.041*s, .25*s, .041*s, navy, 1);
    line(b, x-.45*s, y, .92*s, .018*s, navy, 1);
    line(b, x, y-s, .16*s, .05*s, 0xe85437, 1);
    for (int i = 0; i < 16; ++i) {
        double u = sample(i+409);
        line(b, x + (sample(i+913)-.75)*s*.78, y+s*(.081+.012*i),
             s*(.14+.22*u), s*.008, i%3 ? navy : 0xffe5af, .58-.024*i);
    }
}

CTV ct_render(CT *c, CTV values) {
    double w = get(c,c->request,"width"), h = get(c,c->request,"height");
    double x = get(c,values,"sunX") * w, y = get(c,values,"sunY") * h;
    double s = fmin(h,w*.8), r = .145*s;
    if (w < 1 || h < 1 || w*h > INT32_MAX/4) return c->fail(c,"画幅超出范围");
    void *pixels = NULL;
    CTV image = c->buffer(c,(size_t)w*(size_t)h*4,&pixels);
    if (!image || !pixels) return NULL;
    CTCanvas b = {.width=(size_t)w, .height=(size_t)h, .pixels=pixels, .k=1, .w=w, .h=h};
    const double horizon = .57;
    for (size_t j = 0; j < b.height; ++j) {
        double v = (j+.5) / h;
        unsigned rgb = v < horizon ?
            tint(0xd65c5a,0xffdea1,v/horizon) :
            tint(0x76b1ae,0x0e475c,(v-horizon)/(1-horizon));
        for (size_t i = 0; i < b.width; ++i) {
            uint8_t *p = b.pixels + 4*(i+j*b.width);
            p[0] = rgb>>16; p[1] = rgb>>8; p[2] = rgb; p[3] = 255;
        }
    }
    ct_panel(&b,(CTRect){x-r,y-r,2*r,2*r},r,0xfff8d4,1,0);
    for (int i = 0; i < 17; ++i) {
        double v = sample(i+3);
        line(&b,(sample(i+11)-.15)*w,(.13+.38*v)*h,(.08+.23*sample(i+70))*w,
             h*(.001+.008*sample(i+22)),0xffcd97,.45);
    }
    // Small sunlit pieces get further apart and wider in the foreground.
    for (int i = 0; i < 720; ++i) {
        double u = sample(i+70), t = sample(i+11), v = sample(i+803);
        double row = h*(horizon+(1-horizon)*t*t);
        double len = s*(.012+.13*v)*(.3+t);
        line(&b, u*w, row, len, h*(.001+.002*t), i%2 ? 0x164457 : 0xf9deb1, .21);
        if (i%3 == 0) {
            double px = x + (u-.5)*r*(1.55+.6*t)-len*.45;
            line(&b, px, row, len*.9, h*(.0018+.002*t), 0xffedbb, .94-.5*t);
        }
    }
    const CTPoint far[] = {{0,.35},{.12,.378},{.204,.33},{.272,.364},
        {.36,.47},{.455,.504},{.514,.57}};
    const CTPoint near[] = {{0,.315},{.055,.337},{.121,.447},{.195,.479},
        {.257,.55},{.316,.575},{.35,.601}};
    const CTPoint cap[] = {{.62,.57},{.676,.54},{.713,.532},{.799,.481},
        {.86,.474},{.936,.388},{1,.356}};
    const CTPoint coast[] = {{.76,.59},{.845,.539},{.902,.525},{.932,.478},{1,.439}};
    ridge(&b,far,7,.57,0xb77170);
    ridge(&b,near,7,.601,0x554359);
    ridge(&b,cap,7,.57,0x946073);
    ridge(&b,coast,5,.59,0x37374e);
    for (int i = 0; i < 5; ++i) {
        double bx = (.22+.044*i)*w, by = (.149+.055*sample(i+26))*h;
        double t = (.012+.008*sample(i+82))*s;
        CTPoint wing[] = {{bx-t,by-.47*t},{bx-.4*t,by-.42*t},{bx,by},
                          {bx+.46*t,by-.67*t},{bx+t,by-.81*t}};
        ct_curve(&b,wing,5,0x4a384a,.0025*s);
    }
    yacht(&b,get(c,values,"boatX")*w,get(c,values,"boatY")*h,.225*s);
    return image;
}

static void anchors(CT *c, CTV values, double w, double h, CTPoint p[2]) {
    p[0] = (CTPoint){w*get(c,values,"sunX"),h*get(c,values,"sunY")};
    p[1] = (CTPoint){w*get(c,values,"boatX"),h*get(c,values,"boatY")};
}

CTV ct_draw(CT *c, CTV values, CTV view) {
    CTV paper = c->preview(c);
    if (!paper || !get(c,view,"handles")) return paper;
    CTCanvas b;
    if (!ct_canvas(c,&b)) return NULL;
    size_t length = 0;
    const void *src = c->data(paper,&length);
    if (!src || length != b.width*b.height*4) return c->fail(c,"画幅与预览不一致");
    memcpy(b.pixels,src,length);
    CTPoint p[2];
    anchors(c,values,b.w,b.h,p);
    for (int i = 0; i < 2; ++i) {
        CTRect ring = {p[i].x-10,p[i].y-10,20,20};
        ct_panel(&b,ring,10,0x122839,.78,4);
        ct_panel(&b,ring,10,0xffffff,1,2);
        ct_node(&b,p[i],3.5,0);
    }
    return b.image;
}

CTV ct_interact(CT *c, CTV values, CTV view, CTV event, CTV gesture) {
    CTV result = c->object(c);
    double k = ct_scale(c), w = get(c,event,"width")/k, h = get(c,event,"height")/k;
    CTPoint hit = ct_point(c,event);
    if (!strcmp(c->text(c->get(event,"phase")),"down")) {
        CTPoint p[2];
        anchors(c,values,w,h,p);
        ptrdiff_t i = ct_hit_nodes(hit,p,2,21);
        if (i < 0) return result;
        gesture = c->object(c);
        c->put(c,gesture,"object",c->num(c,i));
        c->put(c,gesture,"dx",c->num(c,hit.x-p[i].x));
        c->put(c,gesture,"dy",c->num(c,hit.y-p[i].y));
        c->put(c,result,"gesture",gesture);
        return result;
    }
    if (!c->get(gesture,"object")) return result;
    int boat = get(c,gesture,"object") != 0;
    double x = (hit.x-get(c,gesture,"dx"))/w, y = (hit.y-get(c,gesture,"dy"))/h;
    CTV next = c->clone(c,values);
    c->put(c,next,boat ? "boatX" : "sunX",c->num(c,clamp(x,.12,.88)));
    c->put(c,next,boat ? "boatY" : "sunY",c->num(c,boat ? clamp(y,.65,.88) : clamp(y,.18,.44)));
    c->put(c,result,"values",next);
    return result;
}
