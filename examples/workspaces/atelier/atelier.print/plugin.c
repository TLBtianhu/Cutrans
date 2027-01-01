#include "Canvas.h"

// Normalized stamp coordinates run from -1 to 1. The same print function
// renders the edited block, the ink samples and the full-bleed repeat.
enum { PAPER=0xfff3d9, BLUE=0x173e60, GREEN=0x168074, GOLD=0xffb63f,
       RED=0xde4c38, BLOSSOM=0xffa38a, SKY=0x84cbcc };

static unsigned cover(unsigned base, unsigned ink, double amount) {
    if (amount <= 0) return base;
    if (amount >= 1) return ink;
    unsigned rgb = 0;
    for (int i=0; i<=16; i+=8) {
        double a = (base >> i) & 255, b = (ink >> i) & 255;
        rgb |= (unsigned)(a + amount*(b-a) + .5) << i;
    }
    return rgb;
}

static unsigned stamp(int n, double x, double y, double scale) {
    double u = fabs(x), v = fabs(y), r = sqrt(x*x + y*y);
    double a = fmax(u, v), b = fmin(u, v);
    #define ink(rgb, color, distance) cover(rgb, color, .5 + scale*(distance))
    switch (n) {
    case 1:
    case 2: {
        // Fold the coordinates into one of eight identical petals.
        double along = fmax(a, (u+v)*.70710678118);
        double across = fmin(b, (a-b)*.70710678118);
        double t = (along-.55)*.58;
        unsigned flower = ink(n==1 ? PAPER : RED, n==1 ? RED : BLOSSOM,
                              .247 - sqrt(t*t + across*across));
        flower = ink(flower, n==1 ? GOLD : BLUE, .325-r);
        return ink(flower, n==1 ? RED : GOLD, .105-r);
    }
    case 3:
    case 6: {
        double diamond = .92 - a - b*.85;
        double cross = .92 - ((u+v) + .85*(a-b))*.70710678118;
        unsigned star = ink(n==3 ? BLUE : GOLD, n==3 ? SKY : PAPER,
                            fmax(diamond,cross)*.76);
        star = ink(star, n==3 ? PAPER : RED, .355-r);
        return ink(star, n==3 ? RED : GOLD, .15-r);
    }
    case 4:
    case 5: {
        // Two arcs meet at opposite corners. Mirroring switches the stem.
        if (n==5) x = -x;
        double dx = x+y > 0 ? x+1 : x-1, dy = x+y > 0 ? y+1 : y-1;
        unsigned leaf = ink(PAPER, x+y > 0 ? GREEN : BLUE, 2-sqrt(dx*dx+dy*dy));
        leaf = ink(leaf, PAPER, .014-fabs(x+y)*.70710678);
        double dot = (x-.64)*(x-.64)+(y-.64)*(y-.64);
        return ink(leaf, GOLD, .14-sqrt(dot));
    }
    case 7: {
        unsigned sun = ink(GREEN, PAPER, .82-r);
        sun = ink(sun, GREEN, .71-r);
        sun = ink(sun, GOLD, .58-r);
        return ink(sun, RED, .31-r);
    }
    default:
        return PAPER;
    }
    #undef ink
}

static void read_tiles(CT *c, CTV values, int tiles[16]) {
    CTV list = c->get(values, "tiles");
    for (int i=0; i<16; ++i) tiles[i] = (int)c->number(c->at(list,i));
}

// Print at the chosen physical scale. For a square projection this is three
// repeats on each axis. Wide or tall formats crop the last repeat.
static void print(CTCanvas *b, CTRect box, const int *tiles, int sample, int count) {
    size_t left = ct_canvas_bound(box.x,b->k,b->width);
    size_t top = ct_canvas_bound(box.y,b->k,b->height);
    size_t right = ct_canvas_bound(box.x+box.w,b->k,b->width);
    size_t bottom = ct_canvas_bound(box.y+box.h,b->k,b->height);
    double size = fmin(box.w,box.h)*b->k/count;
    if (size <= 0) return;
    for (size_t y=top; y<bottom; ++y) {
        double v = y-top+.5;
        int row = (int)(v/size);
        double sy = 2*(v-row*size)/size-1;
        for (size_t x=left; x<right; ++x) {
            double u = x-left+.5;
            int col = (int)(u/size);
            double sx = 2*(u-col*size)/size-1;
            int n = tiles ? tiles[(row%4)*4 + col%4] : sample;
            unsigned rgb = stamp(n, sx, sy, .5*size);
            uint8_t *p = b->pixels+4*(y*b->width+x);
            p[0] = rgb>>16; p[1] = rgb>>8; p[2] = rgb; p[3] = 255;
        }
    }
}

CTV ct_render(CT *c, CTV values) {
    CTCanvas b = {0};
    b.width = (size_t)c->number(c->get(c->request,"width"));
    b.height = (size_t)c->number(c->get(c->request,"height"));
    if (!b.width || !b.height || b.width > INT32_MAX/4/b.height)
        return c->fail(c,"Invalid print size");
    void *pixels = NULL;
    b.image = c->buffer(c,4*b.width*b.height,&pixels);
    if (!b.image || !pixels) return NULL;
    b.pixels = pixels;
    b.k = 1;
    int tiles[16];
    read_tiles(c,values,tiles);
    print(&b, (CTRect){0,0,b.width,b.height}, tiles, 0, 12);
    return b.image;
}

typedef struct {
    CTRect block, repeat, stamps[8];
} Layout;

static Layout layout(double w, double h) {
    Layout l;
    double width = w, height = h;
    if (w >= h*1.1) {
        width = fmin(w*.51,h*.93);
        l.repeat = (CTRect){width,0,w-width,h};
    } else {
        height = fmin(h*.69,w*1.22);
        l.repeat = (CTRect){0,height,w,h-height};
    }
    double side = fmin(width*.84,height*.73);
    l.block = (CTRect){(width-side)*.5,(height-side*1.20)*.5,side,side};
    double pitch = side/8, size = pitch*.78;
    for (int i=0; i<8; ++i) {
        // The blank paper (eraser) is the rightmost sample.
        double x = l.block.x + pitch*(i+.5) - size*.5;
        l.stamps[(i+1)%8] = (CTRect){x,l.block.y+side*1.092,size,size};
    }
    return l;
}

static CTRect grow(CTRect r, double d) {
    return (CTRect){r.x-d,r.y-d,r.w+2*d,r.h+2*d};
}

CTV ct_draw(CT *c, CTV values, CTV view) {
    CTCanvas b;
    if (!ct_canvas(c,&b)) return NULL;
    int tiles[16];
    read_tiles(c,values,tiles);
    int selected = (int)c->number(c->get(view,"stamp"));
    Layout l = layout(b.w,b.h);
    CTRect block = l.block;
    double u = block.w/400;
    int dark = !strcmp(c->text(c->appearance(c)), "dark");
    unsigned desk = dark ? 0x162329 : 0xe8e5d9;
    unsigned mark = dark ? 0xe8ebdd : 0x163c46;
    ct_panel(&b,(CTRect){0,0,b.w,b.h},0,desk,1,0);
    print(&b,l.repeat,tiles,0,12);
    // The master block has registration marks, a fine grid and a paper edge.
    CTRect shadow = grow(block,6*u);
    shadow.y += 4*u;
    ct_panel(&b,shadow,2*u,0x08181c,.14,0);
    ct_panel(&b,grow(block,6*u),u,0xfffcf0,1,0);
    print(&b,block,tiles,0,4);
    for (int i=1; i<4; ++i) {
        double x = block.x+block.w*i/4, y = block.y+block.h*i/4;
        ct_stroke(&b,(CTPoint){x,block.y},(CTPoint){x,block.y+block.h},BLUE,.17,u);
        ct_stroke(&b,(CTPoint){block.x,y},(CTPoint){block.x+block.w,y},BLUE,.17,u);
    }
    for (int j=0; j<4; ++j) {
        double dx = j&1 ? 1 : -1, dy = j&2 ? 1 : -1;
        double x = block.x+(dx>0 ? block.w : 0), y = block.y+(dy>0 ? block.h : 0);
        ct_stroke(&b,(CTPoint){x+dx*12*u,y},(CTPoint){x+dx*20*u,y},mark,.65,u);
        ct_stroke(&b,(CTPoint){x,y+dy*12*u},(CTPoint){x,y+dy*20*u},mark,.65,u);
    }
    for (int i=0; i<8; ++i) {
        CTRect s = l.stamps[i];
        ct_panel(&b,grow(s,1.5*u),u,0xfffcf0,1,0);
        print(&b,s,NULL,i,1);
        if (!i) {
            ct_stroke(&b,(CTPoint){s.x+6*u,s.y+s.h-6*u},
                         (CTPoint){s.x+s.w-6*u,s.y+6*u},RED,.8,2*u);
        }
        if (i==selected) {
            ct_panel(&b,grow(s,4*u),3*u,mark,1,2*u);
            ct_panel(&b,(CTRect){s.x+s.w*.5-3*u,s.y+s.h+10*u,6*u,6*u},3*u,mark,1,0);
        }
    }
    return b.image;
}

CTV ct_interact(CT *c, CTV values, CTV view, CTV event, CTV gesture) {
    CTPoint p = ct_point(c,event);
    Layout l = layout(c->number(c->get(c->request,"width"))/ct_scale(c),
                      c->number(c->get(c->request,"height"))/ct_scale(c));
    CTV out = c->object(c);
    int down = !strcmp(c->text(c->get(event,"phase")),"down");
    if (down) {
        for (int i=0; i<8; ++i) {
            if (!ct_hit_rect(p,grow(l.stamps[i],l.stamps[i].w*.115))) continue;
            CTV next = c->clone(c,view);
            c->put(c,next,"stamp",c->num(c,i));
            c->put(c,out,"view",next);
            return out;
        }
    }
    if (!ct_hit_rect(p,l.block)) return out;
    CTV color = down ? c->get(view,"stamp") : c->get(gesture,"stamp");
    if (!color) return out; // a drag starting in the palette never paints
    int x = (int)fmin(3,(p.x-l.block.x)*4/l.block.w);
    int y = (int)fmin(3,(p.y-l.block.y)*4/l.block.h);
    int lastX = down ? x : (int)c->number(c->get(gesture,"x"));
    int lastY = down ? y : (int)c->number(c->get(gesture,"y"));
    if (!down && lastX==x && lastY==y) return out;
    CTV g = c->object(c);
    c->put(c,g,"stamp",color);
    c->put(c,g,"x",c->num(c,x));
    c->put(c,g,"y",c->num(c,y));
    c->put(c,out,"gesture",g);
    // Interpolate fast strokes across missed cells in this gesture only.
    int steps = (int)fmax(1,fmax(fabs((double)x-lastX),fabs((double)y-lastY)));
    CTV copy = c->clone(c,values);
    CTV tiles = c->clone(c,c->get(values,"tiles"));
    for (int k=1; k<=steps; ++k) {
        int col = (int)round(lastX + (x-lastX)*(double)k/steps);
        int row = (int)round(lastY + (y-lastY)*(double)k/steps);
        c->set(c,tiles,row*4+col,color);
    }
    c->put(c,copy,"tiles",tiles);
    c->put(c,out,"values",copy);
    return out;
}
