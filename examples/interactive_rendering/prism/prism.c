#include "prism.h"
#include <math.h>
#include <stddef.h>

// All coordinates in pixel space, y positive down.
static Point sub(Point a, Point b) { return (Point){a.x-b.x,a.y-b.y}; }
static Point mul(Point a, double k) { return (Point){a.x*k,a.y*k}; }
static double dot(Point a, Point b) { return a.x*b.x+a.y*b.y; }
static double cross(Point a, Point b) { return a.x*b.y-a.y*b.x; }
static Point unit(Point a) { return mul(a,1.0/sqrt(dot(a,a))); }
static Point along(Point a, Point d, double t) { return sub(a,mul(d,-t)); }

static void stroke(Plate p, Point a, Point b, unsigned rgb) {
    Point d = sub(b,a);
    int count = (int)ceil(fmax(fabs(d.x),fabs(d.y))*2) + 1;
    for (int i=0;i<=count;i++) {
        Point q = along(a,d,(double)i/count);
        int x=(int)floor(q.x), y=(int)floor(q.y);
        if (x<0 || x>=PW || y<0 || y>=PH) continue;
        for (int j=0;j<3;j++) {
            uint8_t c=(uint8_t)(rgb>>(16-8*j));
            if (c>p[y][x][j]) p[y][x][j]=c;
        }
    }
}

static void trace(Plate p, const Point v[3], double glass, unsigned tint) {
    Point start={0,143.5}, ray={1,0};
    for (int bounce=0;bounce<12;bounce++) {
        double far=800;
        Point normal={0,0};
        for (int j=0;j<3;j++) {
            Point side=sub(v[(j+1)%3],v[j]), offset=sub(v[j],start);
            double den=cross(ray,side);
            if (fabs(den)<1e-10) continue;
            double t=cross(offset,side)/den, u=cross(offset,ray)/den;
            if (t<=1e-6 || t>=far || u<0 || u>1) continue;
            far=t;
            normal=unit((Point){-side.y,side.x});
        }
        Point hit=along(start,ray,far);
        stroke(p,start,hit,tint);
        if (far==800) break;
        start=hit;
        if (dot(normal,ray)>0) normal=mul(normal,-1);
        double cos_i=-dot(normal,ray);
        double eta=bounce ? glass : 1.0/glass;
        double radicand=1-eta*eta*(1-cos_i*cos_i);
        if (radicand<0) {
            ray=along(ray,normal,2*cos_i); // total internal reflection
        } else {
            ray=along(mul(ray,eta),normal,eta*cos_i-sqrt(radicand));
            if (bounce) {
                stroke(p,start,along(start,ray,800),tint);
                break;
            }
        }
    }
}

void exposure(Plate p, Point top) {
    Point v[3]={top,{350,255},{130,255}};
    for (int y=0;y<PH;y++) for (int x=0;x<PW;x++) {
        Point at={x+0.5,y+0.5};
        int inside=y<255 && cross(sub(v[1],v[0]),sub(at,v[0]))>=0
                        && cross(sub(v[0],v[2]),sub(at,v[2]))>=0;
        int tick=(x%24==0 && y%24==0)?32:0;
        p[y][x][0]=(inside ? 21:8)+tick;
        p[y][x][1]=(inside ? 51:16)+tick;
        p[y][x][2]=(inside ? 73:31)+tick;
        p[y][x][3]=255;
    }
    for(int j=0;j<3;j++) stroke(p,v[j],v[(j+1)%3],0x9ad9e2);
    // Illustrative dispersive glass with exaggerated wavelength separation.
    trace(p,v,1.48,0xff5144);
    trace(p,v,1.52,0x46ff88);
    trace(p,v,1.56,0x628aff);
}
