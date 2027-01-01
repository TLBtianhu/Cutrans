const ct = @import("cutrans");
const matrix = @import("matrix");

export fn sheet_open(raw: *ct.CT, tone: u8, ticket: *?*anyopaque) ?[*]const u8 {
    return matrix.open(raw, tone, ticket, false);
}
export fn sheet_close(raw: *ct.CT, data: [*]const u8, ticket: ?*anyopaque) void {
    matrix.close(raw, data, ticket);
}
