#include "Cutrans.h"
#include <string.h>

CTV ct_render(CT *c, CTV values) {
    CTV rows = c->get(values,"rows"), result = c->object(c);
    double sum = 0;
    for (size_t i = 0; i < c->count(rows); ++i) {
        CTV row = c->at(rows,i);
        sum += c->number(c->get(row,"level"));
    }
    c->put(c,result,"sum",c->num(c,sum));
    return result;
}

CTV ct_action(CT *c, const char *name, CTV values, CTV args) {
    if (strcmp(name,"copy")) return c->fail(c,"未知动作");
    CTV rows = c->get(values,"rows");
    const char *source = c->text(c->get(args,"source"));
    const char *destination = c->text(c->get(args,"destination"));
    CTV from = c->byKey(rows, source), to = c->byKey(rows, destination);
    if (!from || !to) return c->fail(c,"找不到刻度");
    if (!strcmp(source,destination)) return c->fail(c,"请选择两个不同的刻度");

    double level = c->number(c->get(from,"level")) * c->number(c->get(values,"factor"));
    CTV next = c->clone(c,values), list = c->clone(c,rows), row = c->clone(c,to);
    c->put(c,row,"level",c->num(c,level));
    c->setByKey(c,list,destination,row);
    c->put(c,next,"rows",list);
    return next;
}

CTV ct_draw(CT *c, CTV values, CTV view) {
    CTV rows = c->get(values,"rows");
    size_t n = c->count(rows);
    ptrdiff_t selected = ct_index(c,rows,c->get(view,"selected"));
    size_t w = c->number(c->get(c->request,"width")), h = c->number(c->get(c->request,"height"));
    void *bytes;
    CTV image = c->buffer(c,w*h*4,&bytes);
    if (!image) return NULL;
    uint8_t *p = bytes;
    for (size_t y = 0; y < h; ++y) {
        size_t i = y*n/h;
        double level = n ? c->number(c->get(c->at(rows,i),"level")) : 0;
        for (size_t x = 0; x < w; ++x) {
            int active = x < w*level;
            *p++ = active && (ptrdiff_t)i == selected ? 255 : 24;
            *p++ = active ? 192 : 36;
            *p++ = active ? 146 : 52;
            *p++ = 255;
        }
    }
    return image;
}
