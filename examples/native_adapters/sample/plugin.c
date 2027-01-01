// Video and image both use the published RGBA8 sampling contract.
// Forward the borrowed immutable frame. No readback or second pixel buffer.
#include "Cutrans.h"
CTV ct_render(CT *c, CTV values) {
    uint64_t id = (uint64_t)c->number(c->get(values, "source"));
    return c->read(c, id, NULL);
}
