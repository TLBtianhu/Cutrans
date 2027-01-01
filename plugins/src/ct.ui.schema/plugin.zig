const ct = @import("cutrans");

export fn ct_service(raw: *ct.CT, input: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const schema = c.get(input, "schema");
    const fields = c.get(schema, "fields");
    if (c.kind(schema) != ct.abi.CT_OBJECT or c.kind(fields) != ct.abi.CT_OBJECT)
        return c.fail("属性表需要对象字段");

    // Forward the declaration as-is. JSON null lets the virtual form pick
    // visible rows from the current selection without expanding every row.
    const response = c.object() orelse return null;
    c.put(response, "layout", c.get(input, "ui"));
    if (c.count(fields) != 0) {
        if (!c.putText(response, "bounded", "slider") or !c.putNumber(response, "segments", 3)) return null;
    }
    return response;
}
