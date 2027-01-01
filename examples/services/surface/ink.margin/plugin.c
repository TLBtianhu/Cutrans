#include "Cutrans.h"
#include <math.h>

// Keep empty space on the left and below. The top and right insets
// deliberately differ so a centered or unscaled hit region is easy to spot.
CTV ct_service(CT *c, CTV input) {
    double w = c->number(c->get(input, "width"));
    double h = c->number(c->get(input, "height"));
    double a = c->number(c->get(input, "aspect"));
    if (!(w > 0 && h > 0 && a > 0 && isfinite(w + h) && isfinite(a)))
        return c->fail(c, "画布尺寸和比例需要是有限的正数");
    double width = fmin(w * .76, h * .80 * a);
    double height = fmin(h * .80, width / a);
    if (!(width > 0 && height > 0))
        return c->fail(c, "取景比例超出可绘范围");
    CTV rect = c->object(c);
    if (!rect) return NULL;
    c->put(c, rect, "x", c->num(c, w * .95 - width));
    c->put(c, rect, "y", c->num(c, h * .08));
    c->put(c, rect, "width", c->num(c, width));
    c->put(c, rect, "height", c->num(c, height));
    return rect;
}
