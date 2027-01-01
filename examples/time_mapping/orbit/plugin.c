#include "Cutrans.h"
#include "media/Location.h"
#include "media/Region.h"
#include <math.h>

enum { CORE, STEPS, TIDE, RINGS };
static const char *const labels[RINGS] = {"内圈加速", "中圈定格", "外圈折返"};
static const char *const branches[RINGS] = {"core", "steps", "tide"};

static int shutter(double t) { return t >= 0 && t < 4; }

static double clock_at(int ring, double t) {
    if (ring == CORE) return 1 + t * t / 8;
    if (ring == STEPS) return floor(t) + .25;
    return .5 + .5 * (t - 2) * (t - 2);
}

// Quantize the click to the same pixel centre as the rasterizer.
static int annulus(double x, double y, double width, double height) {
    double dx = 2 * floor(x) + 1 - width, dy = 2 * floor(y) + 1 - height;
    double d = fmin(width, height);
    double r2 = (dx * dx + dy * dy) / (d * d);
    return r2 < .36 * .36 ? CORE : r2 < .66 * .66 ? STEPS : TIDE;
}

static int emit(CT *c, CTV out, int ring, double t, double until) {
    CTV p = until > t ? ct_media_interval(c, t, until) : ct_media_time(c, t);
    if (!p) return 0;
    c->put(c,p,"branch",c->str(c,branches[ring]));
    c->put(c,p,"label",c->str(c,labels[ring]));
    CTV input=c->get(c->request,"position");
    if (c->get(input,"x") &&
        !ct_media_point(c,p,c->number(c->get(input,"x")),c->number(c->get(input,"y")))) return 0;
    c->append(c,out,p);
    return 1;
}

CTV ct_locate(CT *c, CTV values) {
    CTV input=ct_media_position(c);
    if (!input) return c->fail(c,"媒体位置无效");
    CTV q = c->request, out = c->array(c);
    if (!out) return NULL;
    const char *branch = c->text(c->get(q,"branch"));
    const char *signal = c->text(c->get(input, "signal"));
    if (signal && strcmp(signal,"image")) return out;
    double t = c->number(c->get(input, "t"));
    int pixel = c->get(input, "x") ? annulus(c->number(c->get(input, "x")),c->number(c->get(input, "y")),
                                         c->number(c->get(input, "width")),c->number(c->get(input, "height"))) : -1;
    for (int i=0; i<RINGS; ++i) {
        if ((pixel >= 0 && pixel != i) || (branch && strcmp(branch,branches[i]))) continue;
        if (!c->number(c->get(q,"reverse"))) {
            if (shutter(t) && !emit(c,out,i,clock_at(i,t),0)) return NULL;
        } else if (i == CORE && t >= 1 && t < 3) {
            if (!emit(c,out,i,sqrt(8*(t-1)),0)) return NULL;
        } else if (i == STEPS && shutter(t) && clock_at(i,t) == t) {
            if (!emit(c,out,i,floor(t),floor(t)+1)) return NULL;
        } else if (i == TIDE && t >= .5 && t <= 2.5) {
            double dt = sqrt(2*t-1);
            if (!emit(c,out,i,2-dt,0)) return NULL;
            // At the turnaround the two roots coincide. Right endpoint is excluded.
            if (dt > 0 && shutter(2+dt) && !emit(c,out,i,2+dt,0)) return NULL;
        }
    }
    return out;
}

static uint8_t channel(double v) { return (uint8_t)fmin(255,v); }

// When unplugged this is a sky chart, with three planets on a shared azimuth.
static void sky(uint8_t *pixels, int w, int h, double t, CTRegion tile) {
    double unit = fmin(w,h), a = fmod(t,4) * 1.5707963267948966;
    double vx = sin(a), vy = -cos(a);
    const double tracks[] = {.24,.51,.82};
    for (int y=tile.y; y<tile.y+tile.height; ++y) for (int x=tile.x; x<tile.x+tile.width; ++x) {
        double dx=(2.*x+1-w)/unit, dy=(2.*y+1-h)/unit;
        double r=sqrt(dx*dx+dy*dy), proj=dx*vx+dy*vy, side=fabs(dx*vy-dy*vx);
        uint32_t noise = (uint32_t)x*26777u + (uint32_t)y*61813u;
        noise = (noise ^ (noise >> 11))*2654435761u;
        double star = (noise & 1023) < 2 ? 100 : 0;
        double cyan = 25/(1+6*r*r), gold = 245/(1+500*r*r);
        if (proj > 0 && proj < .82 && side*unit < 1.6) gold += 135;
        if (r < .056) gold = 255;
        for (int i=0; i<RINGS; ++i) {
            double delta = fabs(r - tracks[i]), dist = hypot(proj-tracks[i],side);
            cyan += 100/(1+40000*delta*delta);
            if (delta*unit < 2.0) cyan += 60;
            if (dist < .042+.009*i) gold = 255;
            else gold += 130/(1+260*dist*dist);
        }
        *pixels++=channel(6 + .16*cyan + gold + star);
        *pixels++=channel(13 + .8*cyan + .76*gold + star);
        *pixels++=channel(28 + cyan + .31*gold + star);
        *pixels++=255;
    }
}

CTV ct_render(CT *c, CTV values) {
    int w=c->number(c->get(c->request,"width")), h=c->number(c->get(c->request,"height"));
    uint64_t source=c->number(c->get(values,"source"));
    double t=c->number(c->get(c->request,"t"));
    CTRegion tile;
    if (!ct_region(c,c->request,&tile)) return c->fail(c,"画面区域无效");
    size_t bytes=(size_t)tile.width*tile.height*4;
    void *raw=NULL;
    CTV image=c->buffer(c,bytes,&raw);
    if (!image || !raw) return NULL;
    if (!source) {
        sky(raw,w,h,t,tile);
        return image;
    }
    if (!shutter(t)) return image;
    // Tiny thumbnails need not intersect all three rings.
    CTImageView frames[RINGS]={0};
    for (int y=tile.y; y<tile.y+tile.height; ++y) for (int x=tile.x; x<tile.x+tile.width; ++x) {
        int ring=annulus(x,y,w,h);
        if (!frames[ring].pixels) {
            CTV q=c->clone(c,c->request), time=c->num(c,clock_at(ring,t));
            if (!q || !time) return NULL;
            c->put(c,q,"t",time);
            CTV frame=c->read(c,source,q);
            if (!frame) return NULL;
            if (!ct_region_view(c,q,frame,&frames[ring])) return c->fail(c,"观测对象图像尺寸错误");
        }
        size_t row=y-tile.y, col=x-tile.x;
        memcpy((uint8_t *)raw+4*(row*tile.width+col),frames[ring].pixels+row*frames[ring].stride+4*col,4);
    }
    return image;
}
