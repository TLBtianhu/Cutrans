#include "Cutrans.h"

// loom.weave 的公开投影为八个整数。只交付针位，不交付工具和配色。
CTV ct_render(CT *c, CTV values) {
    CTV rows = c->array(c);
    if (!rows) return NULL;
    for (int i = 0; i < 8; ++i) {
        char key[] = {'r', '1' + i, 0};
        c->append(c, rows, c->get(values, key));
    }
    return rows;
}
