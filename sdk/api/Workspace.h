#pragma once
#include "Cutrans.h"
// Stateless helpers. The caller owns the GUI policy and route namespace.
static inline void ct_ui_text(CT *c,CTV n,const char *field,const char *s) {
    c->put(c,n,field,c->str(c,s));
}
static inline void ct_ui_number(CT *c,CTV n,const char *field,double x) {
    c->put(c,n,field,c->num(c,x));
}
static inline CTV ct_ui(CT *c,const char *kind) {
    CTV n=c->object(c); ct_ui_text(c,n,"kind",kind);
    return n;
}
static inline CTV ct_add(CT *c,CTV parent,CTV child) {
    CTV list=c->get(parent,"children");
    if (!list) { list=c->array(c); c->put(c,parent,"children",list); }
    c->append(c,list,child);
    return child;
}
static inline CTV ct_label(CT *c,const char *text) {
    CTV n=ct_ui(c,"label"); ct_ui_text(c,n,"text",text); return n;
}
static inline CTV ct_link(CT *c,const char *key,const char *title,const char *route) {
    CTV n=ct_ui(c,"button"); ct_ui_text(c,n,"key",key); ct_ui_text(c,n,"text",title);
    ct_ui_text(c,n,"to",route); return n;
}
static inline CTV ct_root(CT *c,CTV root,const char *route) {
    CTV n=c->object(c); c->put(c,n,"root",root); ct_ui_text(c,n,"route",route); return n;
}
