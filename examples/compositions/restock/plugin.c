#include "Cutrans.h"

// A SKU key is only unique within its own depot.
static CTV selected(CT *c, CTV rows, CTV key) {
    return c->byKey(rows, c->text(key));
}

CTV ct_render(CT *c, CTV values) {
    CTV depot = c->get(values, "depot");
    CTV sku = c->get(values, "sku");
    CTV warehouse = selected(c, c->get(values, "depots"), depot);
    CTV item = warehouse ? selected(c, c->get(warehouse, "items"), sku) : NULL;
    CTV order = c->object(c);
    if (!order) return NULL;
    c->put(c, order, "depot", depot);
    c->put(c, order, "sku", sku);
    if (item) {
        double shortage = c->number(c->get(item, "goal")) - c->number(c->get(item, "stock"));
        CTV count = c->num(c, shortage > 0 ? shortage : 0);
        if (!count) return NULL;
        c->put(c, order, "destination", c->get(warehouse, "name"));
        c->put(c, order, "item", c->get(item, "name"));
        c->put(c, order, "quantity", count);
    }
    return order;
}
