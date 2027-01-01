#include "Canvas.h"

/* One reflecting plane, two receivers. All acoustic distances are in metres.
   The image source is at (x, -y). Gain is regularized at zero distance. */
typedef struct {
    CTPoint source, pair, mic[2], bounce[2];
    double distance[2][2], gain[2][2];
} Scene;
static const double speed = 343;

static double field(CT *c, CTV v, const char *key) {
    return c->number(c->get(v,key));
}

static Scene scene(CT *c, CTV values) {
    Scene s = {0};
    s.source = (CTPoint){field(c,values,"sourceX"), field(c,values,"sourceY")};
    s.pair = (CTPoint){field(c,values,"pairX"), field(c,values,"pairY")};
    double reflect = field(c,values,"reflection");
    for (int i=0; i<2; ++i) {
        CTPoint r = {s.pair.x + (i ? 1 : -1), s.pair.y};
        double dx = r.x - s.source.x;
        s.mic[i] = r;
        s.bounce[i] = (CTPoint){s.source.x + dx*s.source.y/(r.y+s.source.y), 0};
        s.distance[i][0] = hypot(dx, r.y-s.source.y);
        s.distance[i][1] = hypot(dx, r.y+s.source.y);
        for (int j=0; j<2; ++j)
            s.gain[i][j] = .35*(j ? reflect : 1)/(1+.12*s.distance[i][j]);
    }
    return s;
}

/* Bipolar test impulse. Use absolute sample positions and emit only the
   impulse taps inside this block, including the tail of an earlier block. */
static CTV probe(CT *c, const Scene *s) {
    int64_t rate = (int64_t)field(c,c->request,"rate");
    int64_t n = (int64_t)field(c,c->request,"frames");
    if (rate<1 || n<0 || n>INT32_MAX/8) return c->fail(c,"无效的测量采样区间");
    int64_t phase = (int64_t)round(fmod(field(c,c->request,"t"),1.0)*rate);
    void *raw = NULL;
    CTV pcm = c->buffer(c,(size_t)n*2*sizeof(float),&raw);
    if (!pcm || (!raw && n)) return NULL;
    float *out = raw;
    static const double taps[] = {1, .5, -.5, -1};
    for (int i=0; i<2; ++i) for (int j=0; j<2; ++j) {
        int64_t onset = (int64_t)round(rate*s->distance[i][j]/speed);
        for (int k=0; k<4; ++k) {
            int64_t first = (onset+k-phase+rate)%rate;
            for (int64_t a=first; a<n; a+=rate)
                out[2*a+i] += (float)(s->gain[i][j]*taps[k]);
        }
    }
    CTV audio = c->object(c), channels = c->num(c,2), latency = c->num(c,0);
    if (!audio || !channels || !latency) return NULL;
    c->put(c,audio,"channels",channels);
    c->put(c,audio,"latency",latency);
    c->put(c,audio,"pcm",pcm);
    return audio;
}

typedef struct { CTRect room, scope; double metre; } Layout;
static Layout layout(double w, double h) {
    double pad = .055*fmin(w,h);
    int side = w>=2.28*h && w>=480;
    double right = side ? w*.61 : w;
    double bottom = side ? h : h*.68;
    double metre = fmin((right-2*pad)/16,(bottom-2*pad)/8);
    CTRect room = {(right-16*metre)/2,(bottom-8*metre)/2,16*metre,8*metre};
    CTRect scope = side ? (CTRect){right,pad,w-right-pad,h-2*pad}
                        : (CTRect){pad,bottom,w-2*pad,h-bottom-pad*.6};
    return (Layout){room,scope,metre};
}

static CTPoint map(Layout l, CTPoint p) {
    return (CTPoint){l.room.x+p.x*l.metre,l.room.y+p.y*l.metre};
}

static void disk(CTCanvas *b, CTPoint p, double r, unsigned col, double opacity, double line) {
    ct_panel(b,(CTRect){p.x-r,p.y-r,2*r,2*r},r,col,opacity,line);
}

/* Compact bitmap lettering for measurement readouts. */
static void glyph(CTCanvas *b, double x, double y, double d, unsigned color, int index) {
    static const uint8_t rows[][5]={
        {7,5,5,5,7},{2,6,2,2,7},{7,1,7,4,7},{7,1,7,1,7},{5,5,7,1,1},
        {7,4,7,1,7},{7,4,7,5,7},{7,1,1,1,1},{7,5,7,5,7},{7,5,7,1,7},
        {4,4,4,4,7}, /* L */
        {6,5,6,5,5}, /* R */
        {17,27,21,17,17}, /* M */
        {3,4,2,1,6}       /* S */
    };
    int cols = index==12 ? 5 : 3;
    double step = 3*d/cols;
    for (int r=0; r<5; ++r) for (int k=0; k<cols; ++k)
        if (rows[index][r] & (1<<(cols-1-k)))
            ct_panel(b,(CTRect){x+k*step,y+r*d,step,d},0,color,1,0);
}

static void readout(CTCanvas *b, double x, double y, double d, unsigned color, double distance) {
    int n = (int)round(10000*distance/speed);
    glyph(b,x,y,d,color,n/100);
    glyph(b,x+4*d,y,d,color,n/10%10);
    ct_panel(b,(CTRect){x+8*d,y+4*d,d,d},0,color,1,0);
    glyph(b,x+10*d,y,d,color,n%10);
}

typedef struct { unsigned bg, panel, line, ink, direct, echo, source; } Colors;
static void scope(CTCanvas *b, Layout l, const Scene *s, Colors ink, double elapsed) {
    CTRect box=l.scope;
    double row=box.h/2, d=fmin(2.6,fmin(box.w/50,row/13));
    for (int i=0; i<2; ++i) {
        double y=box.y+i*row, x=box.x+4*d;
        ct_panel(b,(CTRect){box.x,y,box.w,row*.93},4,ink.panel,1,0);
        if (d>=1) {
            glyph(b,x,y+2*d,d,ink.ink,10+i);
            readout(b,x+6*d,y+2*d,d,ink.direct,s->distance[i][0]);
            if (s->gain[i][1]) readout(b,x+22*d,y+2*d,d,ink.echo,s->distance[i][1]);
            glyph(b,x+38*d,y+2*d,d,ink.ink,12);
            glyph(b,x+42*d,y+2*d,d,ink.ink,13);
        }
        double base=y+.81*row, top=y+(d<1 ? .13*row : 8*d);
        double width=box.w-8*d;
        ct_stroke(b,(CTPoint){x,base},(CTPoint){x+width,base},ink.line,1,1);
        for (int k=0;k<=7;k++) {
            double tick=x+k*width/7;
            ct_stroke(b,(CTPoint){tick,top},(CTPoint){tick,base},ink.line,.58,1);
        }
        for (int j=1; j>=0; --j) {
            if (!s->gain[i][j]) continue;
            double at = x+width*s->distance[i][j]/(speed*.070);
            double peak = base-(base-top)*sqrt(s->gain[i][j]/.35);
            ct_stroke(b,(CTPoint){at,base},(CTPoint){at,peak},j ? ink.echo : ink.direct,1,2.5);
        }
        if (elapsed<.070) {
            double cursor=x+width*elapsed/.070;
            ct_stroke(b,(CTPoint){cursor,top},(CTPoint){cursor,base},ink.ink,.9,1);
        }
    }
}

/* Travel marks and arrival flashes use the same clock and path lengths as
   the PCM generator. The 120 ms decay only makes detections easier to see. */
static void segment(CTCanvas *b, CTPoint a, CTPoint z, double travel, unsigned color, double alpha) {
    ct_stroke(b,a,z,color,alpha,1.8);
    double len = hypot(z.x-a.x,z.y-a.y);
    if (travel>=0 && travel<len) {
        double t=travel/len;
        CTPoint pulse={a.x+(z.x-a.x)*t,a.y+(z.y-a.y)*t};
        disk(b,pulse,4,color,1,0);
    }
}

static void marker(CTCanvas *b, CTPoint p, double radius, unsigned fill, unsigned text, int letter) {
    disk(b,p,radius,fill,1,0);
    double d = radius/4.1;
    if (d>=1) glyph(b,p.x-1.5*d,p.y-2.5*d,d,text,letter);
}

static void diagram(CTCanvas *b, Layout l, const Scene *s, Colors ink, double elapsed, int grid, int selected) {
    CTRect r=l.room;
    ct_panel(b,r,1,ink.panel,1,0);
    if (grid && l.metre>4) {
        for (int i=1;i<16;i++)
            ct_stroke(b,map(l,(CTPoint){i,0}),map(l,(CTPoint){i,8}),ink.line,i%4 ? .42 : 1,1);
        for (int i=1;i<8;i++)
            ct_stroke(b,map(l,(CTPoint){0,i}),map(l,(CTPoint){16,i}),ink.line,i%4 ? .42 : 1,1);
    }
    ct_panel(b,r,1,ink.line,1,1);
    ct_stroke(b,map(l,(CTPoint){0,0}),map(l,(CTPoint){16,0}),ink.echo,1,3);
    CTPoint src=map(l,s->source), mid=map(l,s->pair);
    double travel=elapsed*speed*l.metre, rad=fmin(12,.48*l.metre);
    for (int i=0;i<2;i++) {
        CTPoint m=map(l,s->mic[i]), bounce=map(l,s->bounce[i]);
        if (s->gain[i][1]) {
            double alpha=.32+.68*s->gain[i][1]/s->gain[i][0];
            segment(b,src,bounce,travel,ink.echo,alpha);
            segment(b,bounce,m,travel-hypot(bounce.x-src.x,bounce.y-src.y),ink.echo,alpha);
            disk(b,bounce,3.5,ink.echo,1,0);
        }
        segment(b,src,m,travel,ink.direct,1);
        for (int j=0;j<2;j++) {
            double since=elapsed-s->distance[i][j]/speed;
            if (s->gain[i][j] && since>=0 && since<.12)
                disk(b,m,rad+4+since*100,j ? ink.echo : ink.direct,1-since/.12,2);
        }
    }
    ct_stroke(b,map(l,s->mic[0]),map(l,s->mic[1]),ink.ink,1,2);
    for (int i=0;i<2;i++) marker(b,map(l,s->mic[i]),rad,ink.direct,ink.bg,10+i);
    marker(b,src,rad,ink.source,ink.bg,13);
    if (selected>=0) {
        CTPoint handle=selected ? mid : src;
        if (selected) disk(b,mid,3.5,ink.ink,1,0);
        disk(b,handle,selected ? rad : rad+5,ink.ink,1,1.5);
    }
    scope(b,l,s,ink,elapsed);
}

static double seconds(CT *c) {
    double t=field(c,c->request,"t");
    return t-floor(t);
}

static CTV image(CT *c, const Scene *s) {
    /* The projection never asks for appearance, viewing scale or selection. */
    CTCanvas b={0};
    b.w=b.width=(size_t)field(c,c->request,"width");
    b.h=b.height=(size_t)field(c,c->request,"height");
    if (!b.width || !b.height || b.width>INT32_MAX/4/b.height)
        return c->fail(c,"测距图画幅超限");
    void *raw=NULL;
    b.image=c->buffer(c,4*b.width*b.height,&raw);
    if (!b.image || !raw) return NULL;
    b.pixels=raw;
    b.k=1;
    Colors palette={0x091422,0x10243a,0x2b4660,0xeaf5ff,0x42e6c1,0xffb95d,0xf4f7ff};
    for (size_t i=0;i<b.width*b.height;++i) {
        uint8_t *p=b.pixels+4*i;
        p[0]=palette.bg>>16; p[1]=palette.bg>>8; p[2]=palette.bg; p[3]=255;
    }
    diagram(&b,layout(b.w,b.h),s,palette,seconds(c),1,-1);
    return b.image;
}

CTV ct_render(CT *c, CTV values) {
    Scene s=scene(c,values);
    CTV result=c->object(c);
    if (!result) return NULL;
    const char *signal=c->text(c->get(c->request,"signal"));
    if (!signal || strcmp(signal,"audio")) {
        CTV pic=image(c,&s);
        if (!pic) return NULL;
        c->put(c,result,"image",pic);
    }
    if (!signal || strcmp(signal,"image")) {
        CTV sound=probe(c,&s);
        if (!sound) return NULL;
        c->put(c,result,"audio",sound);
    }
    return result;
}

static int pair_tool(CT *c, CTV view) {
    const char *tool=c->text(c->get(view,"tool"));
    return tool && !strcmp(tool,"pair");
}

CTV ct_draw(CT *c, CTV values, CTV view) {
    CTCanvas b;
    if (!ct_canvas(c,&b)) return NULL;
    CTInk p=b.ink;
    Colors colors={p.background,p.lane,p.line,p.text,p.accent,p.selected,p.text};
    Scene s=scene(c,values);
    diagram(&b,layout(b.w,b.h),&s,colors,seconds(c),field(c,view,"grid")!=0,pair_tool(c,view));
    return b.image;
}

CTV ct_interact(CT *c, CTV values, CTV view, CTV event, CTV gesture) {
    CTV reply=c->object(c);
    if (!reply) return NULL;
    CTPoint p=ct_point(c,event);
    double k=ct_scale(c);
    Layout l=layout(field(c,event,"width")/k,field(c,event,"height")/k);
    const char *phase=c->text(c->get(event,"phase"));
    if (phase && !strcmp(phase,"down")) {
        gesture=c->object(c);
        if (!gesture) return NULL;
        if (ct_hit_rect(p,l.room)) {
            CTV tool=c->num(c,pair_tool(c,view) ? 2 : 1);
            if (!tool) return NULL;
            c->put(c,gesture,"target",tool);
        }
        c->put(c,reply,"gesture",gesture);
    }
    int target=(int)field(c,gesture,"target");
    if (!target || !(l.metre>0)) return reply;
    double margin=target==2 ? 1 : 0;
    double x=fmin(16-margin,fmax(margin,(p.x-l.room.x)/l.metre));
    double y=fmin(8,fmax(.25,(p.y-l.room.y)/l.metre));
    CTV v=c->clone(c,values);
    CTV a=c->num(c,round(x*100)/100), z=c->num(c,round(y*100)/100);
    if (!v || !a || !z) return NULL;
    c->put(c,v,target==2 ? "pairX" : "sourceX",a);
    c->put(c,v,target==2 ? "pairY" : "sourceY",z);
    c->put(c,reply,"values",v);
    return reply;
}
