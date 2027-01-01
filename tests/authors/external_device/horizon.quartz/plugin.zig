const ct = @import("cutrans");
const Memory = ct.Memory;
const Ref = *anyopaque;

extern fn CGColorSpaceCreateDeviceRGB() ?Ref;
extern fn CGColorSpaceRelease(Ref) void;
extern fn CGBitmapContextCreate(?Ref, usize, usize, usize, usize, Ref, u32) ?Ref;
extern fn CGBitmapContextGetData(Ref) ?[*]const u8;
extern fn CGBitmapContextGetBytesPerRow(Ref) usize;
extern fn CGBitmapContextGetHeight(Ref) usize;
extern fn CGContextSetRGBFillColor(Ref, f64, f64, f64, f64) void;
const Rect = extern struct { x: f64, y: f64, w: f64, h: f64 };
extern fn CGContextFillRect(Ref, Rect) void;
extern fn CGContextFillEllipseInRect(Ref, Rect) void;
extern fn CGContextFlush(Ref) void;
extern fn CGContextRelease(Ref) void;
extern fn os_unfair_lock_lock(*u32) void;
extern fn os_unfair_lock_unlock(*u32) void;

const width = 512;
const height = 256;
const stride = width * 4;
const delay_ms = 900;
const Surface = struct {
    ctx: Ref,
    cost: Memory.Ticket,
    bytes: usize,
    busy: bool = false,

    fn create(m: *Memory, rgb: Ref) !Surface {
        // NULL requests a Quartz-owned bitmap. Big endian + premultiplied last = RGBA8.
        const ctx = CGBitmapContextCreate(null, width, height, 8, stride, rgb, 0x4001) orelse return error.NoBitmap;
        errdefer CGContextRelease(ctx);
        const row = CGBitmapContextGetBytesPerRow(ctx);
        const rows = CGBitmapContextGetHeight(ctx);
        if (row != stride or rows != height) return error.InvalidLayout;
        const cost = m.account(row * rows, .known) orelse return error.NoTicket;
        return .{ .ctx = ctx, .cost = cost, .bytes = row * rows };
    }
    fn release(s: Surface) void {
        CGContextRelease(s.ctx);
        s.cost.release();
    }
};

const Atlas = struct {
    memory: *Memory,
    rgb: Ref,
    color_ticket: Memory.Ticket,
    lock: u32 = 0,
    pages: [8]?Surface = @splat(null),

    pub fn init(m: *Memory, _: void) !Atlas {
        const rgb = CGColorSpaceCreateDeviceRGB() orelse return error.NoDeviceSpace;
        const space_ticket = m.account(0, .unknown) orelse {
            CGColorSpaceRelease(rgb);
            return error.MissingColorTicket;
        };
        var pool = Atlas{ .memory = m, .rgb = rgb, .color_ticket = space_ticket };
        errdefer pool.deinit(m);
        pool.pages[0] = try Surface.create(m, rgb);
        pool.report();
        return pool;
    }

    // Called either under the page lock or with exclusive ownership of the instance.
    fn report(self: *Atlas) void {
        var active: u64 = 0;
        var idle: u64 = 0;
        for (self.pages) |entry| {
            if (entry) |page| {
                if (page.busy) active += page.bytes else idle += page.bytes;
            }
        }
        self.memory.reportPool(self.memory, active, idle, idle, delay_ms);
    }

    fn take(self: *Atlas) !*Surface {
        os_unfair_lock_lock(&self.lock);
        defer os_unfair_lock_unlock(&self.lock);
        for (&self.pages) |*entry| {
            if (entry.* == null) entry.* = try Surface.create(self.memory, self.rgb);
            if (entry.*.?.busy) continue;
            entry.*.?.busy = true;
            self.report();
            return &entry.*.?;
        }
        return error.NoFreePage;
    }

    fn put(self: *Atlas, page: *Surface) void {
        os_unfair_lock_lock(&self.lock);
        defer os_unfair_lock_unlock(&self.lock);
        page.busy = false;
        self.report();
    }

    pub fn shrink(self: *Atlas, _: *Memory) void {
        for (&self.pages) |*entry| {
            if (entry.*) |page| {
                page.release();
                entry.* = null;
            }
        }
        self.report();
    }

    pub fn deinit(self: *Atlas, m: *Memory) void {
        self.shrink(m);
        CGColorSpaceRelease(self.rgb);
        self.color_ticket.release();
    }
};

fn color(ctx: Ref, hex: u24) void {
    const r: f64 = @floatFromInt(hex >> 16);
    const g: f64 = @floatFromInt((hex >> 8) & 255);
    const b: f64 = @floatFromInt(hex & 255);
    CGContextSetRGBFillColor(ctx, r / 255, g / 255, b / 255, 1);
}

fn draw(ctx: Ref, x: u32) void {
    const sun: f64 = @floatFromInt(x);
    color(ctx, 0xffb46e);
    CGContextFillRect(ctx, .{ .x = 0, .y = 0, .w = width, .h = height });
    color(ctx, 0xfff2bd);
    CGContextFillEllipseInRect(ctx, .{ .x = sun - 52, .y = 104, .w = 104, .h = 104 });
    color(ctx, 0xc85150);
    CGContextFillEllipseInRect(ctx, .{ .x = -200, .y = -36, .w = 510, .h = 192 });
    color(ctx, 0x733753);
    CGContextFillEllipseInRect(ctx, .{ .x = 185, .y = -56, .w = 540, .h = 196 });
    color(ctx, 0x212742);
    CGContextFillRect(ctx, .{ .x = 0, .y = 0, .w = width, .h = 113 });
    for (0..14) |i| {
        const n: f64 = @floatFromInt(i);
        const dx: f64 = @floatFromInt((i * 23) % 31);
        color(ctx, if (i < 5) 0xffdd9e else 0xe07162);
        CGContextFillRect(ctx, .{ .x = sun - 66 + dx + n * 2, .y = 108 - n * 8, .w = 106 - n * 5, .h = 3 });
    }
    CGContextFlush(ctx);
}

const Pool = ct.Pool(Atlas, void);
const Handle = struct {
    borrowed: ?Pool,
    atlas: *Atlas,
    page: *Surface,

    fn close(h: Handle) void {
        h.atlas.put(h.page);
        if (h.borrowed) |b| {
            b.release();
        } else {
            const m = h.atlas.memory;
            h.atlas.deinit(m);
            m.allocator().destroy(h.atlas);
        }
    }
};

fn checkout(c: ct.Call) !Handle {
    var status: ct.InstanceStatus = undefined;
    if (Pool.borrow(c, .{ .kind = "quartz.rgba/1", .key = "", .status = &status }, {})) |b| {
        errdefer b.release();
        return .{ .borrowed = b, .atlas = b.item, .page = try b.item.take() };
    }
    if (c.cancelled() or status != .budget) return error.Unavailable;
    const atlas = try c.allocator().create(Atlas);
    errdefer c.allocator().destroy(atlas);
    atlas.* = try Atlas.init(c.memory(), {});
    errdefer atlas.deinit(c.memory());
    return .{ .borrowed = null, .atlas = atlas, .page = try atlas.take() };
}

// Only the caller's stack holds a live ticket. The pixels expire at horizon_close.
export fn horizon_open(raw: *ct.CT, x: u32, token: *?Ref) ?[*]const u8 {
    const c = ct.Call{ .raw = raw };
    const handle = c.allocator().create(Handle) catch return null;
    handle.* = checkout(c) catch {
        c.allocator().destroy(handle);
        return null;
    };
    token.* = handle;
    draw(handle.page.ctx, x);
    return CGBitmapContextGetData(handle.page.ctx);
}

export fn horizon_close(raw: *ct.CT, token: Ref) void {
    const c = ct.Call{ .raw = raw };
    const handle: *Handle = @ptrCast(@alignCast(token));
    handle.close();
    c.allocator().destroy(handle);
}
