#include "../needles.h"

CTV ct_draw(CT *c, CTV values, CTV view) {
    size_t w=c->number(c->get(c->request,"width"));
    size_t h=c->number(c->get(c->request,"height"));
    Board b=board(w,h);
    if (b.step<=0 || w>SIZE_MAX/h/4) return c->fail(c,"卡片尺寸无效");
    int rows[8];
    read_rows(c,values,rows);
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
            uint32_t ink=0xE7D7B7;
            if (u>=0 && u<8 && v>=0 && v<8) {
                double x=u-(int)u-.5, y=v-(int)v-.5;
                double r2=x*x+y*y;
                int on=rows[(int)v] & (128 >> (int)u);
                ink=((int)v&1) ? 0xF5E9D1 : 0xFFF4E0;
                ink=mix(ink,0xCDB895,.5+(.082-r2)*b.step*1.8);
                ink=mix(ink,on ? 0xA63D21 : 0xFFF4E0,.5+(.057-r2)*b.step*2);
                if (mirror && absolute(u-4)*b.step<scale*.5) ink=0xA63D21;
            }
            rgb(p,ink);
        }
    }
    return image;
}
