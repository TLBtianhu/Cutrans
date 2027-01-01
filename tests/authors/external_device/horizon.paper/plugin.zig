const ct = @import("cutrans");
export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    return @import("print").render(raw, values, false);
}
