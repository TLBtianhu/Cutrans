#include "../needles.h"

// 投影到短线段上，按到端点或线身的平方距离做边缘过渡。
static double thread(double x, double y, double pitch) {
    double u = (x+y)*.5;
    u = u<-.29 ? -.29 : u>.29 ? .29 : u;
    double d2 = (x-u)*(x-u) + (y-u)*(y-u);
    return clamp01(.5 + (.007-d2)*pitch*6);
}

CTV ct_draw(CT *c, CTV values, CTV view) {
    size_t w=c->number(c->get(c->request,"width"));
    size_t h=c->number(c->get(c->request,"height"));
    Board b=board(w,h);
    if (b.step<=0 || w>SIZE_MAX/h/4) return c->fail(c,"画板尺寸无效");
    int rows[8];
    read_rows(c,values,rows);
    int guides=c->number(c->get(view,"guides"))!=0;
    int mirror=c->number(c->get(view,"mirror"))!=0;
    double scale=ct_scale(c);
    void *bytes;
    CTV image=c->buffer(c,w*h*4,&bytes);
    if (!image) return NULL;
    uint8_t *p=bytes;
    for (size_t j=0;j<h;++j) {
        double v=(j+.5-b.top)/b.step;
        for (size_t i=0;i<w;++i,p+=4) {
            double u=(i+.5-b.left)/b.step;
            uint32_t bg=0x122837;
            if (u>=0 && v>=0 && u<8 && v<8) {
                double x=u-(int)u-.5, y=v-(int)v-.5;
                double edge=absolute(x)>absolute(y)?absolute(x):absolute(y);
                bg=mix(0x204354,0x122837,(edge-.5)*b.step+scale);
                if (guides && absolute(v-4)*b.step<scale*.6) bg=0x678B90;
                if ((guides || mirror) && absolute(u-4)*b.step<scale*.6)
                    bg=mirror ? 0xF7BB69 : 0x678B90;
                if (rows[(int)v] & (128 >> (int)u)) {
                    bg=mix(bg,0xDF9544,thread(x,y,b.step));
                    bg=mix(bg,0xFFE2A0,thread(x,-y,b.step));
                } else {
                    bg=mix(bg,0x63919B,.5+(.0025-x*x-y*y)*b.step*10);
                }
            }
            rgb(p,bg);
        }
    }
    return image;
}
