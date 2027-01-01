const ct = @import("cutrans");

extern fn square(raw: *ct.CT, index: u8) ct.Value;

export fn lookup(raw: *ct.CT, index: u8) ct.Value {
    const c = ct.Call{ .raw = raw };
    const backend = c.linked("demo.table") orelse return null;
    const result = c.object() orelse return null;
    c.put(result, "value", square(backend.raw, index) orelse return null);
    return result;
}
