#include "Cutrans.h"
CTV ct_render(CT *c,CTV values) {
    CTV req=c->clone(c,c->request);
    c->put(c,req,"unit",c->str(c,"percent"));
    CTV level=c->read(c,c->number(c->get(values,"source")),req);
    CTV out=c->object(c);
    c->put(c,out,"percent",c->get(level,"reading"));
    return out;
}
