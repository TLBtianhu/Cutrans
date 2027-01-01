const ct = @import("cutrans");

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const source: u64 = @intFromFloat(c.number(values, "stock"));
    const key = c.get(values, "lot");
    const keys = c.array() orelse return null;
    c.append(keys, key);
    const request = c.object() orelse return null;
    c.put(request, "keys", keys);
    const catalog = c.catalogQuery(source, "lots", request) orelse return null;
    const rows = c.read(source, request) orelse return null;
    if (c.count(catalog) != 1 or c.count(rows) != 1) return c.fail("请核对批次");
    const row = c.at(rows, 0);
    if (!c.matches(row, "key", c.slice(key) orelse return null)) return c.fail("返回了错误的纸张批次");
    const result = c.object() orelse return null;
    c.put(result, "lot", c.at(catalog, 0));
    const count = c.number(row, "sheets");
    if (!c.putNumber(result, "sheets", count)) return null;
    if (!c.putNumber(result, "copies", @floor(count / c.number(values, "leaves")))) return null;
    return result;
}
