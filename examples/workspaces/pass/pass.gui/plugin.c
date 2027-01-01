#include "Workspace.h"

CTV ct_service(CT *c, CTV in) {
    const char *route=c->text(c->get(in,"route"));
    int focus=route && !strcmp(route,"project");
    int narrow=c->number(c->get(in,"width"))<880;
    CTV root=ct_ui(c,"column"),bar=ct_add(c,root,ct_ui(c,"row"));
    ct_ui_number(c,bar,"height",50);
    ct_ui_number(c,bar,"padding",10);
    ct_ui_number(c,bar,"gap",10);
    c->put(c,bar,"chrome",c->boolean(c,1));
    ct_add(c,bar,ct_label(c,"PASS   /   山口"));
    ct_add(c,bar,ct_ui(c,"spacer"));
    ct_add(c,bar,ct_link(c,"pass/adjust","调景","adjust"));
    ct_add(c,bar,ct_link(c,"pass/project","放映","project"));
    CTV row=ct_add(c,root,ct_ui(c,"row"));
    if (!focus) ct_ui_number(c,ct_add(c,row,ct_ui(c,"outline")),"width",narrow?210:222);
    if (c->number(c->get(in,"id"))>0) {
        CTV stack=ct_add(c,row,ct_ui(c,narrow?"column":"row"));
        ct_add(c,stack,ct_ui(c,"monitor"));
        if (!focus) ct_ui_number(c,ct_add(c,stack,ct_ui(c,"properties")),narrow?"height":"width",narrow?252:338);
        ct_add(c,root,ct_ui(c,"transport"));
    } else ct_add(c,row,ct_ui(c,"empty"));
    return ct_root(c,root,focus?"project":"adjust");
}
