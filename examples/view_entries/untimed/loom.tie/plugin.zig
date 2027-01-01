const ct = @import("cutrans");

// Fixed physical sockets. The public result lists the shafts each treadle lifts.
export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const ties = c.get(values, "ties") orelse return null;
    const lifts = c.array() orelse return null;
    for (0..6) |pedal| {
        const row = c.at(ties, pedal) orelse return null;
        const raised = c.array() orelse return null;
        for (0..4) |shaft| {
            if (c.scalar(c.at(row, shaft)) != 0)
                c.append(raised, c.num(@floatFromInt(shaft + 1)) orelse return null);
        }
        c.append(lifts, raised);
    }
    return lifts;
}
