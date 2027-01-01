// The test reads this projection through MCP to verify the committed value.
CTV ct_render(CT *c, CTV values) {
    CTV result = c->object(c);
    if (!result) return NULL;
    CTV key = c->byKey(c->get(values, "lights"), "key");
    if (key) c->put(c, result, "level", c->get(key, "level"));
    return result;
}
