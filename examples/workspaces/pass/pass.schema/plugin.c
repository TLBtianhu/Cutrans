#include "Workspace.h"

static void field(CT *c, CTV g, const char *path) {
    ct_ui_text(c,ct_add(c,g,ct_ui(c,"field")),"path",path);
}

CTV ct_service(CT *c, CTV in) {
    const char *p=c->text(c->get(in,"plugin"));
    CTV out=c->object(c),layout=c->get(in,"ui");
    if (p && !strcmp(p,"pass.ridge")) {
        layout=ct_ui(c,"group");
        ct_ui_text(c,layout,"title","山口 · 景深");
        field(c,layout,"/snow");
        field(c,layout,"/height");
        field(c,layout,"/sky");
    }
    c->put(c,out,"layout",layout);
    ct_ui_text(c,out,"bounded",c->number(c->get(in,"width"))>320 ? "knob":"number");
    ct_ui_number(c,out,"segments",3);
    return out;
}
