#include "Cutrans.h"
#include <math.h>

static double positive(CT *c, CTV input, const char *key) {
    CTV value = c->get(input, key);
    if (c->kind(value) != CT_NUMBER) return 0;
    double n = c->number(value);
    return isfinite(n) && n > 0 ? n : 0;
}

CTV ct_service(CT *c, CTV input) {
    if (c->kind(input) != CT_OBJECT) return c->fail(c, "取景参数需要一个对象");
    double w = positive(c, input, "width");
    double h = positive(c, input, "height");
    double aspect = positive(c, input, "aspect");
    if (!w || !h || !aspect) return c->fail(c, "width、height、aspect 必须是正数");

    // Work in container points. Leave rounding to the display at its device scale.
    double width = w * 0.84, height = h * 0.84;
    if (aspect > w / h) height = width / aspect;
    else width = height * aspect;
    if (!(width > 0 && height > 0 && width <= w && height <= h))
        return c->fail(c, "取景矩形超出可表示范围");

    CTV box = c->object(c);
    CTV x = c->num(c, (w - width) / 4), y = c->num(c, (h - height) / 5);
    CTV dx = c->num(c, width), dy = c->num(c, height);
    if (!box || !x || !y || !dx || !dy) return NULL;
    c->put(c, box, "x", x);
    c->put(c, box, "y", y);
    c->put(c, box, "width", dx);
    c->put(c, box, "height", dy);
    return box;
}
