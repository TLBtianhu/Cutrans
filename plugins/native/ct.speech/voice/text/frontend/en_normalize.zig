const std = @import("std");
const c = @import("common.zig");
const Str = c.Str;
const names = [_]Str{ "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen" };
const tens = [_]Str{ "", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety" };
const ordinal = [_]Str{ "zeroth", "first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth", "tenth", "eleventh", "twelfth", "thirteenth", "fourteenth", "fifteenth", "sixteenth", "seventeenth", "eighteenth", "nineteenth" };
const measures = [_][3]Str{
    .{ "km/h", "kilometer per hour", "kilometers per hour" }, .{ "km", "kilometer", "kilometers" }, .{ "min", "minute", "minutes" },
    .{ "m", "meter", "meters" },                              .{ "ft", "feet", "feet" },            .{ "L", "liter", "liters" },
    .{ "tbsp", "tablespoon", "tablespoons" },                 .{ "tsp", "teaspoon", "teaspoons" },  .{ "h", "hour", "hours" },
    .{ "s", "second", "seconds" },
    .{ "°C", "degree celsius", "degrees celsius" },
    .{ "°F", "degree fahrenheit", "degrees fahrenheit" },
};
fn scan(s: Str) Str {
    var len: usize = 0;
    while (len < s.len and std.ascii.isDigit(s[len])) len += 1;
    return s[0..len];
}
fn value(s: Str) !u64 {
    return std.fmt.parseInt(u64, s, 10) catch return error.NumberTooLong;
}
const Writer = struct {
    a: c.A,
    buf: c.Buf = .empty,
    fn add(w: *Writer, s: Str) !void {
        try c.append(&w.buf, w.a, s);
    }
    fn cardinal(w: *Writer, n: u64, ord: bool) !void {
        if (n < 20) return w.add(if (ord) ordinal[n] else names[n]);
        if (n < 100) {
            const word = tens[n / 10];
            if (ord and n % 10 == 0) {
                try w.add(word[0 .. word.len - 1]);
                return w.add("ieth");
            }
            try w.add(word);
            if (n % 10 > 0) {
                try w.add("-");
                try w.cardinal(n % 10, ord);
            }
            return;
        }
        const factors = [_]u64{ 100, 1000, 1000000, 1000000000, 1000000000000, 1000000000000000, 1000000000000000000 };
        const suffix = [_]Str{ " hundred", " thousand", " million", " billion", " trillion", " quadrillion", " quintillion" };
        var k = factors.len - 1;
        while (factors[k] > n) k -= 1;
        try w.cardinal(n / factors[k], false);
        try w.add(suffix[k]);
        if (n % factors[k] == 0) {
            if (ord) try w.add("th");
            return;
        }
        try w.add(if (k > 0) ", " else " ");
        try w.cardinal(n % factors[k], ord);
    }
    fn number(w: *Writer, n: u64) !void {
        if (n <= 1000 or n >= 3000) return w.cardinal(n, false);
        if (n >= 2000 and n < 2010) {
            try w.add("two thousand");
            if (n != 2000) {
                try w.add(" ");
                try w.cardinal(n % 100, false);
            }
            return;
        }
        try w.cardinal(n / 100, false);
        if (n % 100 == 0) return w.add(" hundred");
        try w.add(if (n % 100 < 10) " oh " else " ");
        try w.cardinal(n % 100, false);
    }
    fn expand(w: *Writer, s: Str, currency: Str) !usize {
        const d = scan(s);
        var i = d.len;
        var cur = currency;
        var rest = s[i..];
        const n = try value(d);
        if (c.starts(rest, ":") and scan(rest[1..]).len == 2 and n <= 23 and rest[1] < '6') {
            const min = try value(rest[1..3]);
            try w.cardinal(if (n > 12) n - 12 else n, false);
            try w.add(" ");
            if (min == 0) try w.add("o'clock") else try w.cardinal(min, false);
            try w.add(if (n < 12) " a.m." else " p.m.");
            return i + 3;
        }
        if (c.starts(rest, "/") and scan(rest[1..]).len > 0) {
            const denom = scan(rest[1..]);
            const den = try value(denom);
            try w.cardinal(n, false);
            try w.add(" ");
            if (den == 2) try w.add(if (n == 1) "half" else "halves") else {
                try w.cardinal(den, true);
                if (n > 1) try w.add("s");
            }
            return i + 1 + denom.len;
        }
        if (c.starts(rest, ". ")) {
            try w.cardinal(n, true);
            try w.add(",");
            return i + 1;
        }
        for ([_]Str{ "st", "nd", "rd", "th" }) |ending| if (c.starts(rest, ending)) {
            try w.cardinal(n, true);
            return i + 2;
        };
        var dec: Str = "";
        if (c.starts(rest, ".") and scan(rest[1..]).len != 0) {
            dec = scan(rest[1..]);
            i += 1 + dec.len;
            rest = s[i..];
        }
        if (c.starts(rest, "$") or c.starts(rest, "£")) {
            cur = c.first(rest);
            i += cur.len;
        }
        if (cur.len != 0) {
            const usd = c.eq(cur, "$");
            const cents = if (dec.len == 0) 0 else if (dec.len == 1) (try value(dec)) * 10 else try value(dec);
            if (n != 0 or cents == 0) {
                try w.number(n);
                try w.add(if (usd) " dollar" else " pound");
                if (n != 1) try w.add("s");
            }
            if (cents != 0) {
                if (n != 0) try w.add(" and ");
                try w.number(cents);
                try w.add(if (usd) (if (cents == 1) " cent" else " cents") else if (cents == 1) " penny" else " pence");
            }
            return i;
        }
        try w.number(n);
        if (dec.len != 0) {
            try w.add(" point");
            for (dec) |b| {
                try w.add(" ");
                try w.add(names[b - '0']);
            }
        }
        for (measures) |m| if (c.starts(rest, m[0]) and (rest.len == m[0].len or !std.ascii.isAlphabetic(rest[m[0].len]))) {
            try w.add(" ");
            try w.add(m[if (n == 1 and dec.len == 0) @as(usize, 1) else 2]);
            return i + m[0].len;
        };
        return i;
    }
};
fn latin(u: u21) ?u8 {
    if (u < 128 and (std.ascii.isAlphabetic(@intCast(u)) or std.mem.findScalar(u8, " '.,?!-", @intCast(u)) != null)) return @intCast(u);
    return switch (u) {
        'à'...'å' => 'a',
        'À'...'Å' => 'A',
        'ç' => 'c',
        'Ç' => 'C',
        'è'...'ë' => 'e',
        'È'...'Ë' => 'E',
        'ì'...'ï' => 'i',
        'Ì'...'Ï' => 'I',
        'ñ' => 'n',
        'Ñ' => 'N',
        'ò'...'ö' => 'o',
        'Ò'...'Ö' => 'O',
        'ù'...'ü' => 'u',
        'Ù'...'Ü' => 'U',
        'ý', 'ÿ' => 'y',
        'Ý' => 'Y',
        else => null,
    };
}
pub fn normalize(a: c.A, s: Str) !Str {
    var w: Writer = .{ .a = a };
    var i: usize = 0;
    while (i < s.len) {
        const rest = s[i..];
        const ch = c.first(rest);
        if (rest.len >= 4 and (std.ascii.eqlIgnoreCase(rest[0..4], "i.e.") or std.ascii.eqlIgnoreCase(rest[0..4], "e.g."))) {
            try w.add(if (std.ascii.toLower(rest[0]) == 'i') "that is" else "for example");
            i += 4;
            continue;
        }
        if (std.ascii.isDigit(s[i])) {
            var end = i;
            var n: c.Buf = .empty;
            while (end < s.len and (std.ascii.isDigit(s[end]) or (s[end] == ',' and end + 1 < s.len and std.ascii.isDigit(s[end + 1])))) : (end += 1) {
                if (s[end] != ',') try n.append(a, s[end]);
            }
            if (n.items.len != end - i) {
                try w.number(try value(n.items));
                i = end;
            } else i += try w.expand(rest, "");
            continue;
        }
        i += ch.len;
        if (c.contains("$£-", ch) and i < s.len and std.ascii.isDigit(s[i])) {
            const neg = c.eq(ch, "-");
            if (neg) try w.add("negative ");
            i += try w.expand(s[i..], if (neg) "" else ch);
            continue;
        }
        switch (c.cp(ch)) {
            '。' => try w.add("."),
            '？' => try w.add("?"),
            '！' => try w.add("!"),
            '%' => try w.add(" percent"),
            ':', ';', '：', '；', '，', '’', '"' => {},
            else => if (latin(c.cp(ch))) |b| {
                try w.buf.append(a, b);
            },
        }
    }
    var out: c.Buf = .empty;
    for (w.buf.items, 0..) |ch, k| {
        if (k != 0 and w.buf.items[k - 1] != ' ' and std.ascii.isUpper(ch)) try out.append(a, ' ');
        try out.append(a, ch);
    }
    return c.squash(a, out.items, true);
}
