#include "Workspace.h"

// Preserve the image aspect and leave a slightly larger mat below the print.
CTV ct_service(CT *c, CTV input) {
    double w = c->number(c->get(input, "width"));
    double h = c->number(c->get(input, "height"));
    double a = c->number(c->get(input, "aspect"));
    if (!(w > 0 && h > 0 && a > 0))
        return c->fail(c, "留白需要正的容器宽、高和画面比例");
    double width = (w < h * a ? w : h * a) * .94;
    double height = width / a;
    CTV frame = c->object(c);
    ct_ui_number(c, frame, "x", (w - width) * .50);
    ct_ui_number(c, frame, "y", (h - height) * .44);
    ct_ui_number(c, frame, "width", width);
    ct_ui_number(c, frame, "height", height);
    return frame;
}
