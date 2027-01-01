//! A lyric may be an exact oto alias, one kana mora or one romanized
//! mora. Selection is local to the singer. No text-to-speech service.
const std = @import("std");
const lib = @import("bank.zig");
const S = []const u8;
const eq = struct {
    fn same(a: S, b: S) bool {
        return std.mem.eql(u8, a, b);
    }
}.same;
pub const Color = enum { plain, soft, air, edge, strong, smooth, bright };
pub const Style = enum { auto, cv, vcv };
pub fn suffix(t: Color) S {
    return switch (t) {
        .plain => "",
        .soft => "弱",
        .air => "囁",
        .edge => "'",
        .strong => "力",
        .smooth => "滑",
        .bright => "↑",
    };
}
const spellings =
    "a i u e o ka ki ku ke ko ga gi gu ge go sa shi su se so za ji zu ze zo ta chi tsu te to da di du de do na ni nu ne no ha hi fu he ho ba bi bu be bo pa pi pu pe po ma mi mu me mo ya yu yo ra ri ru re ro wa wi we wo n " ++
    "kya kyu kyo gya gyu gyo sha shu sho ja ju jo cha chu cho nya nyu nyo hya hyu hyo bya byu byo pya pyu pyo mya myu myo rya ryu ryo fa fi fe fo ti tu dyu tyu she che je si zi";
const syllables =
    "あ い う え お か き く け こ が ぎ ぐ げ ご さ し す せ そ ざ じ ず ぜ ぞ た ち つ て と だ ぢ づ で ど な に ぬ ね の は ひ ふ へ ほ ば び ぶ べ ぼ ぱ ぴ ぷ ぺ ぽ ま み む め も や ゆ よ ら り る れ ろ わ うぃ うぇ を ん " ++
    "きゃ きゅ きょ ぎゃ ぎゅ ぎょ しゃ しゅ しょ じゃ じゅ じょ ちゃ ちゅ ちょ にゃ にゅ にょ ひゃ ひゅ ひょ びゃ びゅ びょ ぴゃ ぴゅ ぴょ みゃ みゅ みょ りゃ りゅ りょ ふぁ ふぃ ふぇ ふぉ てぃ とぅ でゅ てゅ しぇ ちぇ じぇ すぃ ずぃ";
pub fn mora(text: S) S {
    if (text.len == 0 or text[0] >= 128) return text;
    var lhs = std.mem.tokenizeScalar(u8, spellings, ' ');
    var rhs = std.mem.tokenizeScalar(u8, syllables, ' ');
    while (lhs.next()) |a| {
        const b = rhs.next() orelse return text;
        if (eq(a, text)) return b;
    }
    return text;
}
pub fn vowel(text: S) S {
    const kana = mora(text);
    if (kana.len < 3) return "-";
    const key = kana[kana.len - 3 ..];
    const sets = [_]S{ "あぁかがさざただなはばぱまゃやらわゎゕ", "いぃきぎしじちぢにひびぴみりゐ", "うぅくぐすずつづぬふぶぷむゅゆるゔ", "えぇけげせぜてでねへべぺめれゑ", "おぉこごそぞとどのほぼぽもょよろを", "ん" };
    for (sets, [_]S{ "a", "i", "u", "e", "o", "n" }) |set, v| {
        if (std.mem.find(u8, set, key) != null) return v;
    }
    return "-";
}
fn choose(bank: *const lib.Bank, pre: S, text: S, end: S) ?lib.Voice {
    var key: [256]u8 = undefined;
    const name = std.fmt.bufPrint(&key, "{s}{s}{s}{s}", .{ pre, if (pre.len == 0) @as(S, "") else " ", text, end }) catch return null;
    return bank.find(name);
}
pub fn resolve(bank: *const lib.Bank, text: S, override: S, previous: S, tone: Color, mode: Style) ?lib.Voice {
    if (override.len > 0) return bank.find(override);
    const kana = mora(text);
    const pre = vowel(previous);
    var pass: usize = 0;
    while (pass < (if (tone == .plain) @as(usize, 1) else 2)) : (pass += 1) {
        const tail = if (pass == 0) suffix(tone) else "";
        if (mode != .cv) if (choose(bank, pre, kana, tail)) |v| return v;
        if (mode == .vcv and !eq(pre, "-")) continue;
        if (choose(bank, "", kana, tail)) |v| return v;
        if (choose(bank, "*", kana, tail)) |v| return v;
        if (choose(bank, "-", kana, tail)) |v| return v;
        if (eq(kana, "を")) if (choose(bank, "", "お", tail)) |v| return v;
    }
    return bank.find(text);
}
test "mora conversion and final vowel" {
    try std.testing.expectEqualStrings("しゅ", mora("shu"));
    try std.testing.expectEqualStrings("u", vowel("shu"));
    try std.testing.expectEqualStrings("n", vowel("ん"));
    try std.testing.expectEqualStrings("i", vowel("a い"));
}
