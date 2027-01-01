#include "Cutrans.h"

/* Exercise a real upstream movie and an ordinary, stateless image pass.
   'note' is deliberately never read. */
CTV ct_render(CT *c, CTV v) {
    uint64_t id = (uint64_t)c->number(c->get(v,"source"));
    int k = (int)c->number(c->get(v,"amount"));
    CTV frame = c->read(c,id,NULL);
    if (!frame) return NULL;
    size_t n = 0;
    const unsigned char *p = c->data(frame,&n);
    size_t w = (size_t)c->number(c->get(c->request,"width"));
    size_t h = (size_t)c->number(c->get(c->request,"height"));
    if (!p || n != 4*w*h) return c->fail(c,"此测试需要整幅 RGBA");
    void *out = NULL;
    CTV result = c->buffer(c,n,&out);
    if (!result || !out) return NULL;
    unsigned char *q = out;
    for (size_t y = 0; y < h; ++y) {
        size_t dy = 4*w;
        for (size_t x = 0; x < w; ++x) {
            size_t i = y*dy + x*4;
            for (size_t ch = 0; ch < 3; ++ch) {
                size_t j = i+ch;
                int dx = p[x+1<w?j+4:j]-p[x?j-4:j];
                int dv = p[y+1<h?j+dy:j]-p[y?j-dy:j];
                int z = p[j]+k*((dx<0?-dx:dx)+(dv<0?-dv:dv))/4;
                q[j]=(unsigned char)(z>255?255:z);
            }
            q[i+3]=p[i+3];
        }
    }
    return result;
}
