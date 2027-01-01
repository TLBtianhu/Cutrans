#include "Workspace.h"

CTV ct_service(CT *c, CTV in) {
    double w=c->number(c->get(in,"width")),h=c->number(c->get(in,"height"));
    double a=c->number(c->get(in,"aspect"));
    if (!(w>0 && h>0 && a>0)) return c->fail(c,"invalid canvas");
    double width=.92*(w<h*a ? w : h*a), height=width/a;
    CTV out=c->object(c);
    ct_ui_number(c,out,"x",(w-width)/2);
    ct_ui_number(c,out,"y",(h-height)/2);
    ct_ui_number(c,out,"width",width);
    ct_ui_number(c,out,"height",height);
    return out;
}
