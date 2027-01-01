#include "Timeline.h"
#include <stdio.h>
#ifndef M_PI
#define M_PI 3.14159265358979323846
#endif
#include "sonar.c"

static double num(CT *c, CTV obj, const char *key) {
    return c->number(c->get(obj,key));
}
static void put(CT *c, CTV obj, const char *key, double v) {
    c->put(c,obj,key,c->num(c,v));
}

// The independent model uses firing order. The adapter also retains identities for editing.
typedef struct { Tank tank; CTV bank[SHOTS], shot[SHOTS]; } Run;
static Run load(CT *c, CTV values, int audio) {
    Run r={0};
    r.tank.speed=num(c,values,"speed");
    if (audio) r.tank.reflectivity=num(c,values,"gain");
    for (int i=0; i<SHOTS; ++i) {
        r.bank[i]=c->at(c->get(values,"banks"),i/2);
        r.shot[i]=c->at(c->get(r.bank[i],"shots"),i%2);
        r.tank.m[i]=num(c,r.shot[i],"distance");
    }
    return r;
}

CTV ct_render(CT *c, CTV values) {
    Run r=load(c,values,1);
    double rate=num(c,c->request,"rate"), t=num(c,c->request,"t");
    size_t n=(size_t)num(c,c->request,"frames");
    void *dst=NULL;
    CTV pcm=c->buffer(c,n*sizeof(float),&dst);
    if (!dst) return NULL;
    if (t<2 && t+n/rate>0) {
        if (rate==RATE && n<INT32_MAX-SAMPLES)
            trace(&r.tank,(int)lround(t*RATE),n,dst);
        else {
            // The model runs at 48 kHz. Interpolate only for other requested rates.
            for (size_t j=0;j<n;j++) {
                double pos=(t+j/rate)*RATE;
                if (pos<0 || pos>=SAMPLES) continue;
                float q[2];
                trace(&r.tank,(int)pos,2,q);
                ((float *)dst)[j]=q[0]+(pos-floor(pos))*(q[1]-q[0]);
            }
        }
    }
    CTV audio=c->object(c);
    c->put(c,audio,"pcm",pcm);
    put(c,audio,"channels",1);
    put(c,audio,"latency",0);
    return audio;
}

static CTTimeRange scope(CT *c, CTV view) {
    CTTimeRange rng={num(c,view,"first"),num(c,view,"span")};
    if (num(c,view,"follow")) rng=ct_time_page(rng,num(c,c->request,"t"));
    return rng;
}
static CTRect chart(double w,double h) {
    return (CTRect){18,42,w-36,h-72};
}
static CTPoint knob(const Tank *tank,CTAxis axis,CTRect plot,int i) {
    double sec=0.5*i+lround(2*tank->m[i]*RATE/tank->speed)/(double)RATE;
    return (CTPoint){ct_map(axis,sec),plot.y+plot.h*.27};
}

// Compact instrument digits. All sizes below are logical points.
static void digits(CTCanvas *b, double x, double y, double k, unsigned ink, const char *s) {
    static const char symbols[]="0123456789.ms-";
    static const unsigned short face[]={
        075557,022222,071747,071717,055711,074717,074757,071111,075757,075717,000002,007555,074717,000700
    };
    for (;*s;s++,x+=4*k) {
        const char *p=strchr(symbols,*s);
        if (!p) continue;
        if (*s=='m') {
            ct_panel(b,(CTRect){x,y+k,5*k,k},0,ink,1,0);
            for (int j=0;j<3;++j)
                ct_panel(b,(CTRect){x+2*j*k,y+2*k,k,3*k},0,ink,1,0);
            x+=2*k;
            continue;
        }
        unsigned short mask=face[p-symbols];
        for (int j=0;j<15;++j) if (mask&(1u<<(14-j)))
            ct_panel(b,(CTRect){x+(j%3)*k,y+(j/3)*k,k,k},0,ink,1,0);
    }
}
static int selected(CT *c, CTV view, Run *r, int i) {
    return !strcmp(c->text(c->get(view,"bank")),c->text(c->get(r->bank[i],"$id"))) &&
           !strcmp(c->text(c->get(view,"shot")),c->text(c->get(r->shot[i],"$id")));
}
CTV ct_draw(CT *c, CTV values, CTV view) {
    CTCanvas b;
    if (!ct_canvas(c,&b)) return NULL;
    CTRect plot=chart(b.w,b.h);
    if (plot.w<20 || plot.h<48) return b.image;
    Run r=load(c,values,1);
    CTTimeRange range=scope(c,view);
    CTAxis axis=ct_time_axis(range,plot);
    double step=range.span>.8 ? .1 : range.span>.16 ? .02 : range.span>.04 ? .005 : .001;
    double stride=plot.w*step/range.span;
    double x0=ct_map(axis,0);
    double base=plot.y+.65*plot.h;
    ct_panel(&b,plot,5,b.ink.lane,1,0);
    ct_grid(&b,plot,(CTPoint){x0,base},stride,plot.h*.16);
    ct_ruler(&b,(CTRect){plot.x,25,plot.w,12},x0,stride/5,5);
    double next=plot.x;
    for (int i=0;i<=(int)(2/step);++i) {
        double x=ct_map(axis,i*step);
        char text[22];
        snprintf(text,sizeof text,"%dms",(int)lround(1000*i*step));
        if (ct_label_fit(&next,b.w-8,x,6*strlen(text)+3,14))
            digits(&b,x,10,1.5,b.ink.muted,text);
    }
    float *raw=NULL,*peak=NULL;
    size_t width=(size_t)ceil(plot.w*b.k);
    c->buffer(c,4*SAMPLES,(void **)&raw);
    c->buffer(c,4*width,(void **)&peak);
    if (!raw || !peak) return NULL;
    trace(&r.tank,0,SAMPLES,raw);
    struct Label { double x,y,k,width; unsigned ink; char text[24]; } labels[SHOTS];
    int count=0;
    next=5;
    for (int i=0;i<SHOTS;++i) {
        Reading echo=measure(raw+i*PERIOD,r.tank.speed);
        double x=ct_map(axis,.5*i);
        CTPoint p=knob(&r.tank,axis,plot,i);
        int sel=selected(c,view,&r,i);
        unsigned ink=sel?b.ink.selected:b.ink.accent;
        double left=fmax(x,plot.x), right=fmin(p.x,plot.x+plot.w);
        if (sel) {
            double end=fmin(ct_map(axis,.5*i+.5),plot.x+plot.w);
            if (end>left) ct_selection(&b,(CTRect){left,plot.y,end-left,plot.h});
        }
        if (right>left) {
            ct_note(&b,(CTRect){left,p.y-3,right-left,6},ink,.57,sel);
            ct_tick_at(&b,plot,axis,.5*i,0,1);
        }
        if (p.x<plot.x || p.x>=plot.x+plot.w) continue;
        ct_stroke(&b,p,(CTPoint){p.x,base},ink,.7,1);
        ct_node(&b,p,sel?8:6,sel);
        char text[24];
        snprintf(text,sizeof text,"%.2fm",echo.metres);
        double size=plot.h<90 ? 1.5 : 2.2;
        double labelWidth=size*(4*strlen(text)+2);
        double labelX=fmin(b.w-labelWidth-5,fmax(5,p.x-labelWidth/2));
        if (ct_label_fit(&next,b.w,labelX,labelWidth,6)) {
            double y=plot.y+plot.h*.135-size*2.5;
            struct Label *l=&labels[count++];
            *l=(struct Label){labelX,y,size,labelWidth,ink,{0}};
            strcpy(l->text,text);
        }
    }
    for (size_t x=0;x<width;++x) {
        double t=ct_unmap(axis,plot.x+x/b.k);
        double dt=range.span/width;
        int lo=(int)floor(fmax(0,fmin(SAMPLES,t*RATE)));
        int hi=(int)ceil(fmax(0,fmin(SAMPLES,(t+dt)*RATE)));
        double maxamp=0;
        for (int j=lo;j<hi;++j) maxamp=fmax(maxamp,fabs(raw[j]));
        peak[x]=(float)(base-maxamp*.36*plot.h);
    }
    ct_plot(&b,plot.x,1/b.k,peak,width,base,b.ink.trace,1.5,.46);
    for (size_t x=0;x<width;++x) peak[x]=(float)(2*base-peak[x]);
    ct_plot(&b,plot.x,1/b.k,peak,width,base,b.ink.trace,1.5,.46);
    double cursor=ct_map(axis,num(c,c->request,"t"));
    if (cursor>=plot.x && cursor<plot.x+plot.w) {
        ct_stroke(&b,(CTPoint){cursor,27},(CTPoint){cursor,b.h-26},b.ink.info,1,2);
        ct_panel(&b,(CTRect){cursor-4,24,8,5},2,b.ink.info,1,0);
    }
    // A cursor crossing a number must not obscure the measured distance.
    for (int i=0;i<count;++i) {
        struct Label l=labels[i];
        ct_panel(&b,(CTRect){l.x-3,l.y-2,l.width+6,l.k*5+4},3,b.ink.lane,1,0);
        digits(&b,l.x,l.y,l.k,l.ink,l.text);
    }
    double sx=plot.w*range.first/2;
    double ex=plot.w*(range.first+range.span)/2;
    ct_panel(&b,(CTRect){plot.x,b.h-16,plot.w,5},2,b.ink.line,1,0);
    if (ex>0 && sx<plot.w)
        ct_panel(&b,(CTRect){plot.x+fmax(0,sx),b.h-16,fmin(plot.w,ex)-fmax(0,sx),5},2,b.ink.accent,1,0);
    return b.image;
}

CTV ct_interact(CT *c,CTV values,CTV view,CTV event,CTV gesture) {
    CTRect plot=chart(num(c,c->request,"width")/ct_scale(c),num(c,c->request,"height")/ct_scale(c));
    CTPoint p=ct_point(c,event);
    CTV out=c->object(c);
    if (plot.w<20 || plot.h<48) return out;
    if (!strcmp(c->text(c->get(event,"phase")),"down")) {
        CTTimeRange range=scope(c,view);
        CTAxis axis=ct_time_axis(range,plot);
        CTV g=c->object(c);
        put(c,g,"a",axis.a); put(c,g,"b",axis.b);
        put(c,g,"x",p.x);
        if (p.y<plot.y) put(c,g,"ruler",1);
        else {
            Run r=load(c,values,0); // Gain affects the envelope but not the hit geometry.
            CTPoint v[SHOTS];
            for (int i=0;i<SHOTS;++i) v[i]=knob(&r.tank,axis,plot,i);
            int i=(int)ct_hit_nodes(p,v,SHOTS,11);
            if (i<0 || v[i].x<plot.x || v[i].x>=plot.x+plot.w) return out;
            CTV choice=c->clone(c,view);
            c->put(c,choice,"bank",c->get(r.bank[i],"$id"));
            // Rebind identical child keys explicitly when changing banks.
            int rebound=strcmp(c->text(c->get(view,"bank")),c->text(c->get(r.bank[i],"$id"))) &&
                !strcmp(c->text(c->get(view,"shot")),c->text(c->get(r.shot[i],"$id")));
            c->put(c,choice,"shot",rebound ? c->str(c,"") : c->get(r.shot[i],"$id"));
            c->put(c,out,"view",choice);
            c->put(c,g,"bank",c->get(r.bank[i],"$id"));
            c->put(c,g,"shot",c->get(r.shot[i],"$id"));
            put(c,g,"metres",r.tank.m[i]);
            put(c,g,"speed",r.tank.speed);
        }
        c->put(c,out,"gesture",g);
        return out;
    }
    if (!c->get(gesture,"x")) return out;
    CTAxis axis={num(c,gesture,"a"),num(c,gesture,"b"),plot.x,plot.x+plot.w,0};
    double origin=ct_unmap(axis,num(c,gesture,"x")), now=ct_unmap(axis,p.x);
    if (c->get(gesture,"ruler")) {
        double start=fmax(0,fmin(origin,now)), end=fmin(2,fmax(origin,now));
        CTTimeRange range={0,2};
        if (end-start>=.01) range=ct_time_fit(range,start,end);
        CTV v=c->clone(c,view);
        put(c,v,"first",range.first); put(c,v,"span",range.span);
        c->put(c,v,"follow",c->boolean(c,0));
        c->put(c,out,"view",v);
    } else {
        const char *bank=c->text(c->get(gesture,"bank"));
        const char *shot=c->text(c->get(gesture,"shot"));
        if (!*c->text(c->get(view,"shot"))) {
            CTV choice=c->clone(c,view);
            c->put(c,choice,"shot",c->get(gesture,"shot"));
            c->put(c,out,"view",choice);
        }
        double m=num(c,gesture,"metres")+(now-origin)*num(c,gesture,"speed")*.5;
        CTV banks=c->clone(c,c->get(values,"banks"));
        CTV row=c->clone(c,c->byKey(banks,bank));
        CTV shots=c->clone(c,c->get(row,"shots"));
        CTV probe=c->clone(c,c->byKey(shots,shot));
        put(c,probe,"distance",fmin(55,fmax(2,m)));
        c->setByKey(c,shots,shot,probe);
        c->put(c,row,"shots",shots);
        c->setByKey(c,banks,bank,row);
        CTV copy=c->clone(c,values);
        c->put(c,copy,"banks",banks);
        c->put(c,out,"values",copy);
    }
    return out;
}
