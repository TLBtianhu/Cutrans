#include "Cutrans.h"

static CTV read_source(CT *c, CTV values) {
    uint64_t source = (uint64_t)c->number(c->get(values, "source"));
    return c->read(c, source, NULL);
}

CTV ct_render(CT *c, CTV values) {
    // Two readers of the exact same material on the same snapshot.
    CTV a = read_source(c,values);
    if (!a) return NULL;
    CTV b = read_source(c,values);
    if (!b) return NULL;
    size_t n, m;
    const void *left = c->data(a,&n), *right = c->data(b,&m);
    if (!left || !right || n != m || memcmp(left,right,n))
        return c->fail(c,"inconsistent source");
    return b;
}

CTV ct_action(CT *c,const char *name,CTV values,CTV args) {
    (void)name;
    (void)args;
    CTV source = read_source(c,values);
    if (!source) return NULL;
    size_t n;
    const unsigned char *p = c->data(source,&n);
    if (!p || n < 4) return c->fail(c,"missing sample");
    CTV result = c->clone(c,values);
    c->put(c,result,"level",c->num(c,p[0]));
    return result;
}
