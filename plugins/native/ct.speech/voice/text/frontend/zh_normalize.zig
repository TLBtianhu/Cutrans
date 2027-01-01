// Number, date, time and punctuation handling for the v2 Chinese dictionary.
const std = @import("std");
const c = @import("common.zig");
const Str = c.Str;
const digits = [_]Str{ "零", "一", "二", "三", "四", "五", "六", "七", "八", "九" };
const small = [_]Str{ "", "十", "百", "千" };
const groups = [_]Str{ "", "万", "亿", "兆" };
const units = "处台架枚趟幅平方堵间床株批项例列篇栋注亩封艘把目套段人所朵匹张座回场尾条个首阙阵网炮顶丘棵只支袭辆挑担颗壳窠曲墙群腔砣座客贯扎捆刀令打手罗坡山岭江溪钟队单双对出口头脚板跳枝件贴针线管名位身堂课本页家户层丝毫厘分钱两斤担铢石钧锱忽千微克公寸尺丈里寻常铺程米撮勺合升斗盘碗碟叠桶笼盆盒杯斛锅簋篮罐瓶壶卮盏箩箱煲啖袋钵年月日季刻时周天秒小旬纪岁世更夜春夏秋冬代伏辈丸泡粒幢堆根道面片块元亿万千百美十吨角毛";
fn scan(s: Str) Str {
    var i: usize = 0;
    while (i < s.len and std.ascii.isDigit(s[i])) i += 1;
    return s[0..i];
}
fn value(s: Str) usize {
    return std.fmt.parseInt(usize, s, 10) catch 0;
}
const Writer = struct {
    a: c.A,
    buf: c.Buf = .empty,
    fn add(w: *Writer, s: Str) !void {
        try c.append(&w.buf, w.a, s);
    }
    fn serial(w: *Writer, s: Str, alt: bool) !void {
        for (s) |d| try w.add(if (alt and d == '1') "幺" else digits[d - '0']);
    }
    fn cardinal(w: *Writer, s: Str) !void {
        const t = std.mem.trimStart(u8, s, "0");
        if (t.len == 0) return w.add("零");
        if (t.len > 16) return w.serial(t, false);
        var gap = false;
        var seen = false;
        var group_nonzero = false;
        for (t, 0..) |d, i| {
            const order = t.len - 1 - i;
            const unit = order % 4;
            if (d == '0') {
                gap = seen;
            } else {
                if (gap) try w.add("零");
                gap = false;
                if (!(i == 0 and d == '1' and unit == 1)) try w.add(digits[d - '0']);
                try w.add(small[unit]);
                seen = true;
                group_nonzero = true;
            }
            if (unit == 0 and group_nonzero) {
                try w.add(groups[order / 4]);
                group_nonzero = false;
            }
        }
    }
    fn number(w: *Writer, s: Str) !usize {
        const n = scan(s);
        var end = n.len;
        var rest = s[end..];
        if (n.len == 4 and rest.len >= 6 and c.contains("-/.", rest[0..1]) and rest[3] == rest[0] and scan(rest[1..]).len == 2 and scan(rest[4..]).len == 2 and value(rest[1..3]) <= 12 and value(rest[4..6]) <= 31) {
            try w.serial(n, false);
            try w.add("年");
            try w.cardinal(rest[1..3]);
            try w.add("月");
            try w.cardinal(rest[4..6]);
            try w.add("日");
            return end + 6;
        }
        if ((n.len == 4 or n.len == 2) and c.starts(rest, "年")) {
            try w.serial(n, false);
            try w.add("年");
            end += "年".len;
            const month = scan(s[end..]);
            if (month.len > 0 and month.len <= 2 and value(month) <= 12 and c.starts(s[end + month.len ..], "月")) {
                try w.cardinal(month);
                try w.add("月");
                end += month.len + "月".len;
            }
            const day = scan(s[end..]);
            const unit = c.first(s[end + day.len ..]);
            if (day.len > 0 and day.len <= 2 and value(day) <= 31 and c.contains("日号", unit)) {
                try w.cardinal(day);
                try w.add(unit);
                end += day.len + unit.len;
            }
            return end;
        }
        if (n.len <= 2 and value(n) <= 23 and c.starts(rest, ":") and scan(rest[1..]).len == 2 and rest[1] < '6') {
            try w.cardinal(n);
            try w.add("点");
            const min = rest[1..3];
            if (c.eq(min, "30")) try w.add("半") else if (!c.eq(min, "00")) {
                if (min[0] == '0') try w.add("零");
                try w.cardinal(min);
                try w.add("分");
            }
            end += 3;
            rest = s[end..];
            if (c.starts(rest, ":") and scan(rest[1..]).len == 2) {
                if (!c.eq(rest[1..3], "00")) {
                    if (rest[1] == '0') try w.add("零");
                    try w.cardinal(rest[1..3]);
                    try w.add("秒");
                }
                end += 3;
            }
            if (c.starts(s[end..], "-") or c.starts(s[end..], "~")) {
                try w.add("至");
                end += 1;
            }
            return end;
        }
        if (c.starts(rest, "/") and scan(rest[1..]).len != 0) {
            const denom = scan(rest[1..]);
            try w.cardinal(denom);
            try w.add("分之");
            try w.cardinal(n);
            return end + 1 + denom.len;
        }
        var decimal: Str = "";
        if (c.starts(rest, ".") and scan(rest[1..]).len > 0) {
            decimal = scan(rest[1..]);
            end += 1 + decimal.len;
            rest = s[end..];
            if (c.starts(rest, ".") and scan(rest[1..]).len > 0) {
                try w.serial(n, false);
                try w.add("点");
                try w.serial(decimal, false);
                while (c.starts(rest, ".") and scan(rest[1..]).len > 0) {
                    const part = scan(rest[1..]);
                    try w.add("点");
                    try w.serial(part, false);
                    end += 1 + part.len;
                    rest = s[end..];
                }
                return end;
            }
        }
        const next = c.first(rest);
        const percent = c.eq(next, "%");
        if (percent) try w.add("百分之");
        if (value(n) == 2 and decimal.len == 0 and c.contains(units, next)) {
            try w.add("两");
        } else if (n.len >= 3 and decimal.len == 0 and !percent and !c.contains(units, next) and !c.eq(next, "℃")) try w.serial(n, true) else try w.cardinal(n);
        if (decimal.len != 0) {
            const d = std.mem.trimEnd(u8, decimal, "0");
            if (d.len != 0) {
                try w.add("点");
                try w.serial(d, false);
            }
        }
        if (percent) end += 1;
        if (c.eq(next, "℃")) {
            try w.add("度");
            end += next.len;
        }
        return end;
    }
};
pub fn normalize(a: c.A, input: Str, t2s: c.Table) !Str {
    var simple: Writer = .{ .a = a };
    var it = (try std.unicode.Utf8View.init(input)).iterator();
    while (it.nextCodepointSlice()) |ch| {
        switch (c.cp(ch)) {
            ' ', '—', '《', '》', '【', '】', '<', '>', '{', '}', '(', ')', '（', '）', '#', '&', '@', '“', '”', '_', '|', '\\' => {},
            '０'...'９' => try simple.buf.append(a, @intCast(c.cp(ch) - '０' + '0')),
            '嗯' => try simple.add("恩"),
            '呣' => try simple.add("母"),
            '①'...'⑨' => try simple.add(digits[c.cp(ch) - '①' + 1]),
            '⑩' => try simple.add("十"),
            else => try simple.add(t2s.get(ch) orelse ch),
        }
    }
    const s = simple.buf.items;
    var w: Writer = .{ .a = a };
    var i: usize = 0;
    while (i < s.len) {
        const rest = s[i..];
        if (std.ascii.isDigit(s[i])) {
            i += try w.number(rest);
            continue;
        }
        if (c.starts(rest, "...")) {
            try w.add("…");
            i += 3;
            continue;
        }
        const ch = c.first(rest);
        i += ch.len;
        const next_number = i < s.len and std.ascii.isDigit(s[i]);
        const prev_number = i > ch.len and std.ascii.isDigit(s[i - ch.len - 1]);
        switch (c.cp(ch)) {
            '一'...0x9fa5, '!', ',', '?', '…', '.' => try w.add(ch),
            '￥', '^', '：', '；', '，', '、', '·', '。', '！', '？' => try w.add(if (c.contains("￥^", ch)) "," else c.punct(ch)),
            '$' => try w.add("."),
            '~', '～' => try w.add(if (prev_number and next_number) "至" else "…"),
            '/' => try w.add("每"),
            '+' => try w.add("加"),
            '-' => {
                var mark: Str = "减";
                if (!prev_number and next_number) {
                    var suffix = s[i + scan(s[i..]).len ..];
                    if (c.starts(suffix, ".")) suffix = suffix[1 + scan(suffix[1..]).len ..];
                    mark = if (c.starts(suffix, "℃") or c.starts(suffix, "摄氏度") or c.starts(suffix, "度")) "零下" else "负";
                }
                try w.add(mark);
            },
            '×' => try w.add("乘"),
            '÷' => try w.add("除"),
            '=' => try w.add(if (prev_number and next_number) "等于" else "等"),
            'α' => try w.add("阿尔法"),
            'β' => try w.add("贝塔"),
            'γ', 'Γ' => try w.add("伽玛"),
            'π', 'Π' => try w.add("派"),
            else => {},
        }
    }
    return c.squash(a, w.buf.items, false);
}
