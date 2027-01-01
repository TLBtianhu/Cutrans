const ct = @import("cutrans");
const Canvas = ct.Canvas;
const V = ct.Value;
const R = Canvas.Rect;

fn f(n: usize) f64 {
    return @floatFromInt(n);
}

const Socket = struct {
    pedal: usize,
    shaft: usize,

    fn value(self: Socket, c: ct.Call, ties: V) V {
        return c.at(c.at(ties, self.pedal), self.shaft);
    }

    fn key(self: Socket) [9:0]u8 {
        var buf = "/ties/0/0".*;
        buf[6] += @intCast(self.pedal);
        buf[8] += @intCast(self.shaft);
        return buf;
    }
};

const Board = struct {
    rect: R,
    across: bool,
    rear: bool,

    fn init(c: ct.Call, view: V, rect: R) Board {
        return .{
            .rect = rect,
            .across = c.matches(view, "columns", "treadles"),
            .rear = c.number(c.get(view, "side"), "rear") != 0,
        };
    }

    fn cell(b: Board, socket: Socket) R {
        const p = if (b.rear) 5 - socket.pedal else socket.pedal;
        const x = if (b.across) p else socket.shaft;
        const y = if (b.across) socket.shaft else p;
        const w = b.rect.w / (if (b.across) @as(f64, 6) else 4);
        const h = b.rect.h / (if (b.across) @as(f64, 4) else 6);
        return .{ .x = b.rect.x + f(x) * w, .y = b.rect.y + f(y) * h, .w = w, .h = h };
    }
};

fn inset(r: R, d: f64) R {
    return .{ .x = r.x + d, .y = r.y + d, .w = r.w - d * 2, .h = r.h - d * 2 };
}

// Number the two physical axes even at small sizes. Copper = treadle, blue = shaft.
fn marker(b: Canvas, x: f64, y: f64, pitch: f64, index: usize, color: u32) void {
    const digits = [_]*const [15:0]u8{
        "010110010010111", "111001111100111", "111001111001111",
        "101101111001001", "111100111001111", "111100111101111",
    };
    const u = @min(4, pitch / 15);
    b.panel(.{ .x = x - u * 4.5, .y = y - u * 4.5, .w = u * 9, .h = u * 9 }, 1.5 * u, color, 0.11, 0);
    for (digits[index], 0..) |bit, i| {
        if (bit == '1') b.panel(.{ .x = x + (f(i % 3) - 1.5) * u, .y = y + (f(i / 3) - 2.5) * u, .w = u, .h = u }, 0, color, 1, 0);
    }
}

// Repeat one straight threading and six treadles in order. The swatch
// shows the cloth face even when the operator faces the rear of the loom.
fn swatch(b: Canvas, c: ct.Call, ties: V, area: R) void {
    const d = area.w / 24;
    b.panel(inset(area, -0.6 * d), d * 0.6, 0x152939, 1, 0);
    for (0..24) |row| {
        const pedal = c.at(ties, row % 6);
        for (0..24) |column| {
            const up = c.scalar(c.at(pedal, column % 4)) != 0;
            const x = area.x + f(column) * d;
            const y = area.y + f(row) * d;
            const thread: R = if (up)
                .{ .x = x + 0.05 * d, .y = y - 0.10 * d, .w = d * 0.9, .h = d * 1.2 }
            else
                .{ .x = x - 0.10 * d, .y = y + 0.05 * d, .w = d * 1.2, .h = d * 0.9 };
            b.panel(thread, d * 0.24, if (up) 0xf4c790 else 0x2a7391, 1, 0);
            const shine: R = if (up)
                .{ .x = x + 0.26 * d, .y = y, .w = d * 0.2, .h = d }
            else
                .{ .x = x, .y = y + 0.26 * d, .w = d, .h = d * 0.2 };
            b.panel(shine, 0, 0xffffff, 0.26, 0);
        }
    }
}

export fn ct_draw(raw: *ct.CT, values: V, view: V) V {
    const c = ct.Call{ .raw = raw };
    const b = Canvas.init(c) orelse return null;
    const targets = b.targets(c) orelse return null;
    const pos = c.get(c.request(), "position");
    const ties = c.get(values, "ties") orelse return null;
    const edit = c.matches(view, "tool", "tie");
    const sample = b.w >= 290 and b.w > b.h * 0.88;
    const sample_size = if (sample) @min(0.34 * b.w, 0.74 * b.h) else 0;
    const width = b.w - sample_size * 1.23;
    var board = Board.init(c, view, .{});
    const cols: f64 = if (board.across) 6 else 4;
    const rows = 10 - cols;
    const d = @min(width / (cols + 1.8), b.h / (rows + 1.8));
    board.rect = .{ .x = (width - d * (cols - 0.9)) / 2, .y = (b.h - d * (rows - 0.9)) / 2, .w = cols * d, .h = rows * d };
    b.panel(inset(board.rect, -0.04 * d), d * 0.15, b.ink.lane, 1, 0);
    for (0..6) |pedal| {
        for (0..4) |shaft| {
            const socket = Socket{ .pedal = pedal, .shaft = shaft };
            const r = board.cell(socket);
            const on = socket.value(c, ties) orelse return null;
            const focus = c.number(pos, "treadle") == f(pedal + 1) and c.number(pos, "shaft") == f(shaft + 1);
            const x = r.x + 0.5 * d;
            const y = r.y + 0.5 * d;
            if (shaft == 0) {
                if (board.across) marker(b, x, board.rect.y - d * 0.55, d, pedal, b.ink.selected)
                else marker(b, board.rect.x - d * 0.55, y, d, pedal, b.ink.selected);
            }
            if (pedal == 0) {
                if (board.across) marker(b, board.rect.x - d * 0.55, y, d, shaft, b.ink.info)
                else marker(b, x, board.rect.y - d * 0.55, d, shaft, b.ink.info);
            }
            b.panel(inset(r, 0.04 * d), d * 0.10, b.ink.control, 0.75, 0);
            b.panel(inset(r, 0.19 * d), d, b.ink.major, 0.65, 0.023 * d);
            if (c.scalar(on) != 0) {
                b.panel(inset(r, 0.21 * d), d, b.ink.info, 1, 0);
                b.stroke(.{ .x = x - 0.11 * d, .y = y + 0.11 * d }, .{ .x = x + 0.11 * d, .y = y - 0.11 * d }, b.ink.lane, 1, d * 0.065);
            } else {
                b.panel(inset(r, 0.44 * d), d, b.ink.major, 0.8, 0);
            }
            if (focus) b.panel(inset(r, 0.07 * d), d * 0.12, b.ink.selected, 1, 0.055 * d);
            const key = socket.key();
            if (!targets.add(.{ .key = &key, .action = if (edit) "toggle" else "locate", .rect = r, .value = on })) return null;
        }
    }
    if (sample) swatch(b, c, ties, .{ .x = width + 0.08 * sample_size, .y = (b.h - sample_size) / 2, .w = sample_size, .h = sample_size });
    return targets.withPlot(.{ .rect = board.rect, .mapping = .pick });
}

export fn ct_interact(raw: *ct.CT, values: V, view: V, event: V, gesture: V) V {
    const c = ct.Call{ .raw = raw };
    const out = c.object() orelse return null;
    if (c.matches(event, "phase", "down")) {
        const plot = Canvas.Plot.read(c, event) orelse return out;
        const board = Board.init(c, view, plot.rect);
        const point = Canvas.point(c, event);
        for (0..6) |pedal| {
            for (0..4) |shaft| {
                const socket = Socket{ .pedal = pedal, .shaft = shaft };
                if (!Canvas.hitRect(point, board.cell(socket))) continue;
                const pos = c.object() orelse return null;
                if (!c.putNumber(pos, "treadle", f(pedal + 1)) or !c.putNumber(pos, "shaft", f(shaft + 1))) return null;
                c.put(out, "gesture", pos);
                if (c.matches(view, "tool", "tie")) {
                    const result = c.clone(values) orelse return null;
                    const ties = c.clone(c.get(values, "ties")) orelse return null;
                    const row = c.clone(c.at(ties, pedal)) orelse return null;
                    c.set(row, shaft, c.boolean(c.scalar(c.at(row, shaft)) == 0) orelse return null);
                    c.set(ties, pedal, row);
                    c.put(result, "ties", ties);
                    c.put(out, "values", result);
                }
                return out;
            }
        }
    } else if (c.matches(event, "phase", "up") and c.get(gesture, "treadle") != null) {
        c.put(out, "position", gesture);
    }
    return out;
}
