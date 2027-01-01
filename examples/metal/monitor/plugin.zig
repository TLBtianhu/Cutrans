const ct = @import("cutrans");

extern fn atelierMonitor(raw: *ct.CT, projection: ct.Value) ct.Value;

export fn ct_play(raw: *ct.CT, projection: ct.Value) ct.Value {
    return atelierMonitor(raw, projection);
}
