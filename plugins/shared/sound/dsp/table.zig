//! Common definitions for the rack and independently compiled processors.
const std = @import("std");
pub const limit = 32;
pub const Values = [limit]f64;
pub const Id = enum(u32) {
    utility,
    equalizer,
    dynamic,
    compressor,
    gate,
    deess,
    punch,
    multiband,
    ducker,
    rider,
    drive,
    clip,
    harmonics,
    field,
    room,
    echo,
    chorus,
    phaser,
    motion,
    doubler,
    limiter,
    meter,
    cleanup,
    pitch,
    contour,
    hum,
    plosive,
    prism,
    plate,
    carve,
    @"align",
    impulse,
    rack,
    silk,
    near,
    formant,
    pub fn spectralMask(id: Id) bool {
        return id == .carve or id == .silk or id == .near or id == .formant;
    }
};
pub const Family = enum { level, tone, dynamics, space, motion, finish };
const Text = [:0]const u8;
/// Physical controls are declared once. Convert these constants to the
/// editor's Control or the standalone composition's Param at compile time.
pub const Control = struct {
    key: Text,
    title: Text,
    unit: Text,
    low: f64,
    high: f64,
    initial: f64,
    shape: enum { linear, log, steps } = .linear,
    choices: Text = "",
};
fn linear(key: Text, label: Text, unit: Text, lo: f64, hi: f64, def: f64) Control {
    return .{ .key = key, .title = label, .unit = unit, .low = lo, .high = hi, .initial = def };
}
fn log(key: Text, label: Text, unit: Text, lo: f64, hi: f64, def: f64) Control {
    var c = linear(key, label, unit, lo, hi, def);
    c.shape = .log;
    return c;
}
fn select(key: Text, label: Text, list: Text, def: f64) Control {
    var c = linear(key, label, "", 0, @floatFromInt(std.mem.countScalar(u8, list, '|')), def);
    c.shape = .steps;
    c.choices = list;
    return c;
}
fn hz(k: Text, name: Text, lo: f64, hi: f64, v: f64) Control {
    return log(k, name, "Hz", lo, hi, v);
}
fn db(k: Text, name: Text, lo: f64, hi: f64, v: f64) Control {
    return linear(k, name, "dB", lo, hi, v);
}
fn pct(k: Text, name: Text, v: f64) Control {
    return linear(k, name, "%", 0, 100, v);
}
fn mix(v: f64) Control {
    return pct("mix", "Mix", v);
}
fn cut(v: f64) Control {
    return db("threshold", "Threshold", -72, 0, v);
}
fn attack(v: f64) Control {
    return log("attack", "Attack", "ms", 0.05, 200, v);
}
fn release(v: f64) Control {
    return log("release", "Release", "ms", 4, 2400, v);
}
fn ratio(v: f64) Control {
    return log("ratio", "Ratio", ":1", 1, 40, v);
}
fn q(v: f64) Control {
    return log("q", "Q", "", 0.15, 20, v);
}
fn amount(v: f64) Control {
    return pct("amount", "Amount", v);
}
fn bell(comptime n: Text, f: f64) [3]Control {
    return .{
        hz("hz" ++ n, "Band " ++ n, 20, 20000, f),
        db("db" ++ n, "Gain " ++ n, -24, 24, 0),
        log("q" ++ n, "Q " ++ n, "", 0.15, 30, 1),
    };
}
const out = db("output", "Output", -24, 24, 0);
const input = db("input", "Input", -24, 24, 0);
const balance = linear("balance", "Balance", "%", -100, 100, 0);
const stereo = select("channel", "Channel", "Stereo|Mid|Side|Left|Right", 0);
const detector = select("listen", "Monitor", "Output|Key|Difference", 0);
const focus = hz("key_hp", "Key HP", 15, 8000, 80);
const hicut = hz("key_lp", "Key LP", 200, 21000, 17000);
const hold = linear("hold", "Hold", "ms", 0, 600, 60);
const knee = db("knee", "Knee", 0, 18, 6);
const makeup = db("makeup", "Make-up", -12, 24, 0);
const roof = db("ceiling", "Ceiling", -24, 0, -1);
const push = db("drive", "Drive", -6, 30, 5);
const width = linear("width", "Width", "%", 0, 200, 100);
const depth = pct("depth", "Depth", 50);
const speed = hz("speed", "Rate", 0.015, 12, 0.32);
const phase = linear("phase", "Stereo phase", "deg", 0, 180, 90);
const tempo = select("sync", "Sync", "Free|1/32|1/16T|1/16|1/8T|1/8|1/8 D|1/4|1/4 D|1/2|1 bar", 0);
pub const beats = [_]f64{ 0, 0.125, 1.0 / 6.0, 0.25, 1.0 / 3.0, 0.5, 0.75, 1, 1.5, 2, 4 };
const regen = linear("feedback", "Feedback", "%", -93, 93, 10);
const eq = [_]Control{ hz("hp", "High pass", 10, 1500, 10), hz("lp", "Low pass", 1300, 22000, 22000), hz("low", "Low shelf", 25, 900, 100), db("bass", "Bass", -18, 18, 0), hz("high", "High shelf", 1000, 20000, 9500), db("air", "Air", -18, 18, 0) } ++
    bell("1", 80) ++ bell("2", 240) ++ bell("3", 620) ++ bell("4", 1500) ++ bell("5", 4200) ++ bell("6", 7800) ++
    [_]Control{ stereo, out };

fn contourBand(comptime n: Text, f: f64, width_q: f64) [6]Control {
    return .{
        hz("hz" ++ n, "Band " ++ n, 20, 20000, f),
        db("db" ++ n, "Gain " ++ n, -24, 24, 0),
        log("q" ++ n, "Q " ++ n, "", 0.15, 30, width_q),
        db("threshold" ++ n, "Threshold " ++ n, -84, 0, -30),
        db("range" ++ n, "Range " ++ n, -18, 18, 0),
        select("channel" ++ n, "Route " ++ n, "Stereo|Mid|Side|Left|Right", 0),
    };
}
const contour = contourBand("1", 150, 1) ++ contourBand("2", 450, 1.5) ++ contourBand("3", 2800, 2) ++ contourBand("4", 6800, 2) ++ [_]Control{
    attack(8), release(110), ratio(3), knee, select("listen", "Monitor", "Output|Difference|Key 1|Key 2|Key 3|Key 4", 0), out,
};
pub const Spec = struct {
    id: Id,
    name: Text,
    cn: Text,
    family: Family,
    tag: Text,
    controls: []const Control,
    aux: bool = false,
    pub fn defaults(s: Spec) Values {
        var v: Values = @splat(0);
        for (s.controls, 0..) |c, i| v[i] = c.initial;
        return v;
    }
};
fn fx(id: Id, name: Text, cn: Text, family: Family, tag: Text, aux: bool, knobs: []const Control) Spec {
    return .{ .id = id, .name = name, .cn = cn, .family = family, .tag = tag, .aux = aux, .controls = knobs };
}
pub const catalog = block: {
    @setEvalBranchQuota(8000);
    break :block [_]Spec{
        fx(.utility, "Utility", "增益与相位", .level, "Fx|Tools", false, &.{
            input,                                               balance,                                         select("route", "Route", "Stereo|Swap|Mono|Left|Right|Mid|Side|Encode MS|Decode MS", 0),
            select("phase", "Invert", "Off|Left|Right|Both", 0), linear("align", "L/R offset", "ms", -40, 40, 0), select("dc", "DC filter", "Off|On", 0),
            out,
        }),
        fx(.equalizer, "Equalizer", "参数均衡", .tone, "Fx|EQ", false, &eq),
        fx(.dynamic, "Dynamic EQ", "动态均衡", .tone, "Fx|EQ|Dynamics", true, &.{
            hz("hz", "Frequency", 30, 20000, 2700), q(1.6),   db("gain", "Static gain", -15, 15, 0), db("range", "Dynamic range", -18, 18, -4.5),
            cut(-26),                               ratio(3), attack(6),                             release(120),
            stereo,                                 detector, out,
        }),
        fx(.compressor, "Compressor", "总线压缩", .dynamics, "Fx|Dynamics", true, &.{
            cut(-18), ratio(3), attack(18), release(125), knee, linear("rms", "RMS window", "ms", 0, 60, 8), focus, makeup, mix(100), detector,
        }),
        fx(.gate, "Gate", "门限与扩展", .dynamics, "Fx|Dynamics", true, &.{
            cut(-45), db("hysteresis", "Hysteresis", 0, 18, 5), db("floor", "Range", -90, 0, -45), attack(0.6), hold, release(110), focus, hicut, ratio(6), detector,
        }),
        fx(.deess, "De-esser", "齿音控制", .dynamics, "Fx|Dynamics", true, &.{
            hz("hz", "Frequency", 1800, 15000, 6700),       q(1.2),   cut(-33), db("range", "Range", 0, 20, 7), attack(0.4), release(72),
            select("mode", "Method", "Band|Shelf|Wide", 0), detector, out,
        }),
        fx(.punch, "Transient", "瞬态塑形", .dynamics, "Fx|Dynamics", false, &.{
            db("attack", "Attack", -18, 18, 4),    db("sustain", "Sustain", -18, 18, 0), log("time", "Window", "ms", 10, 200, 55),
            hz("hp", "Detector HP", 15, 5500, 30), mix(100),                             out,
        }),
        fx(.multiband, "Bands", "三段压缩", .dynamics, "Fx|Dynamics", true, &.{
            hz("low", "Low split", 40, 900, 180),      hz("high", "High split", 950, 12000, 3200),
            db("lo_t", "Low threshold", -60, 0, -21),  log("lo_r", "Low ratio", ":1", 1, 20, 2),
            db("lo_g", "Low gain", -18, 18, 0),        db("mid_t", "Mid threshold", -60, 0, -18),
            log("mid_r", "Mid ratio", ":1", 1, 20, 2), db("mid_g", "Mid gain", -18, 18, 0),
            db("hi_t", "High threshold", -60, 0, -26), log("hi_r", "High ratio", ":1", 1, 20, 2),
            db("hi_g", "High gain", -18, 18, 0),       attack(10),
            release(110),                              select("solo", "Solo", "Off|Low|Mid|High", 0),
            mix(100),                                  out,
        }),
        fx(.ducker, "Ducker", "侧链避让", .dynamics, "Fx|Dynamics", true, &.{
            cut(-32),                                                db("range", "Range", 0, 30, 6),        attack(8), hold,     release(240), focus, hicut,
            select("mode", "Target", "Stereo|Mid|Side|Presence", 0), hz("hz", "Presence", 80, 12500, 1800), q(0.7),    detector,
        }),
        fx(.rider, "Level", "电平跟随", .level, "Fx|Dynamics", false, &.{
            db("target", "Target RMS", -42, -6, -20),    db("floor", "Ignore below", -80, -24, -47), db("boost", "Max lift", 0, 18, 6),         db("down", "Max cut", 0, 18, 8),
            log("window", "Window", "ms", 20, 800, 180), log("down_ms", "Fall", "ms", 4, 1000, 60),  log("up_ms", "Rise", "ms", 20, 3500, 380), out,
        }),
        fx(.drive, "Drive", "染色与饱和", .tone, "Fx|Distortion", false, &.{
            push,                         select("style", "Circuit", "Soft|Asymmetric|Tape|Sine", 0), linear("bias", "Bias", "%", -50, 50, 0),
            db("tilt", "Tone", -9, 9, 0), hz("hp", "Low cut", 10, 800, 10),                           mix(65),
            out,
        }),
        fx(.clip, "Clip", "削峰", .finish, "Fx|Distortion|Mastering", false, &.{
            input, db("threshold", "Threshold", -24, 0, -1), linear("knee", "Softness", "%", 0, 95, 35), select("difference", "Monitor", "Output|Removed", 0),
        }),
        fx(.harmonics, "Harmonics", "谐波激励", .tone, "Fx|Distortion", false, &.{
            select("band", "Source", "High|Low", 0), hz("hz", "Split", 45, 16000, 4500), push, amount(18), pct("even", "Even", 28), select("solo", "Solo", "Off|Harmonics", 0), out,
        }),
        fx(.field, "Field", "声场与低频归中", .space, "Fx|Spatial", false, &.{
            width,   hz("mono", "Mono below", 10, 650, 100),          db("mid", "Mid", -24, 12, 0),                          db("side", "Side", -24, 12, 0),
            balance, linear("rotate", "Rotation", "deg", -90, 90, 0), select("solo", "Monitor", "Stereo|Mono|Sides|M/S", 0), out,
        }),
        fx(.room, "Room", "空间混响", .space, "Fx|Reverb", true, &.{
            linear("predelay", "Pre-delay", "ms", 0, 200, 18), log("decay", "Decay", "s", 0.15, 16, 1.9), linear("size", "Size", "%", 25, 160, 92),
            pct("diffusion", "Diffusion", 75),                 hz("damp", "Damping", 800, 20000, 7200),   hz("hp", "Low cut", 20, 1800, 140),
            width,                                             db("duck", "Ducking", 0, 24, 0),           mix(20),
            out,
        }),
        fx(.echo, "Echo", "节拍回声", .space, "Fx|Delay", true, &.{
            log("time", "Time", "ms", 1, 4000, 310),       tempo,                              linear("regen", "Feedback", "%", 0, 96, 36), pct("cross", "Ping pong", 75),
            linear("spread", "R offset", "%", -40, 40, 0), hz("hp", "Low cut", 15, 3000, 105), hz("lp", "High cut", 500, 20000, 6900),      db("duck", "Ducking", 0, 24, 3),
            mix(23),                                       out,
        }),
        fx(.chorus, "Chorus", "合唱与镶边", .motion, "Fx|Modulation", false, &.{
            speed, log("delay", "Delay", "ms", 0.25, 35, 14), depth, phase, regen, mix(38), out,
        }),
        fx(.phaser, "Phaser", "移相", .motion, "Fx|Modulation", false, &.{
            speed, hz("hz", "Centre", 100, 7500, 850), depth, phase, regen, select("stages", "Stages", "2|4|6|8", 2), mix(50), out,
        }),
        fx(.motion, "Motion", "声像与颤音", .motion, "Fx|Modulation", false, &.{
            speed, tempo, depth, select("mode", "Modulate", "Pan|Tremolo|Rotate", 0), select("wave", "LFO", "Sine|Triangle|Pulse", 0), pct("phase", "Start", 0), out,
        }),
        fx(.doubler, "Double", "双轨与微移调", .motion, "Fx|Pitch Shift", false, &.{
            linear("left", "L cents", "ct", -1200, 1200, -7), linear("right", "R cents", "ct", -1200, 1200, 8),
            linear("delay", "Delay", "ms", 0, 80, 10),        linear("offset", "R offset", "ms", 0, 45, 8),
            log("grain", "Grain", "ms", 12, 95, 44),          width,
            mix(25),                                          out,
        }),
        fx(.limiter, "Limiter", "真峰值限制", .finish, "Fx|Dynamics|Mastering", false, &.{
            input,                                                      roof, release(120), linear("look", "Smoothing", "%", 0, 100, 75), select("difference", "Monitor", "Output|Removed", 0),
            select("detection", "Detection", "Sample|True peak 8x", 1),
        }),
        fx(.meter, "Meter", "响度与相位", .finish, "Fx|Analyzer", false, &.{
            select("mode", "Monitor", "Stereo|Mono|Sides|Left|Right|Swap", 0), db("level", "Listen trim", -36, 12, 0),
            select("reset", "Integrate", "Run|Reset|Hold", 0),
        }),
        fx(.cleanup, "Clean", "频谱降噪", .tone, "Fx|Restoration", true, &.{
            db("floor", "Noise floor", -95, -20, -57),                     db("range", "Reduction", 0, 48, 14), pct("smooth", "Smoothing", 66),
            select("mode", "Profile", "Threshold|Adaptive|Learn|Hold", 1), mix(100),                            select("residual", "Monitor", "Output|Removed", 0),
        }),
        fx(.pitch, "Tune", "单音校准", .motion, "Fx|Pitch Shift", false, &.{
            select("root", "Key", "C|C#|D|D#|E|F|F#|G|G#|A|A#|B", 0), select("scale", "Scale", "Chromatic|Major|Minor|Pentatonic|Minor pent.", 0),
            amount(70),                                               log("speed", "Retune", "ms", 1, 300, 36),
            linear("shift", "Shift", "st", -12, 12, 0),               hz("low", "Min pitch", 45, 280, 75),
            hz("a4", "A4", 420, 460, 440),                            mix(100),
        }),
        fx(.contour, "Contour", "四段动态均衡", .tone, "Fx|EQ", true, &contour),
        fx(.hum, "Hum", "电源与谐波抑制", .tone, "Fx|Restoration", false, &.{
            select("base", "Line", "50 Hz|60 Hz", 0),                             linear("tune", "Drift", "Hz", -3, 3, 0),
            select("last", "Up to", "1|2|3|4|5|6|7|8|9|10|11|12|13|14|15|16", 5), select("series", "Series", "All|Odd|Even|Single", 0),
            db("range", "Depth", 0, 60, 33),                                      hz("bandwidth", "Width", 0.35, 10, 2.5),
            stereo,                                                               select("listen", "Monitor", "Output|Removed", 0),
            out,
        }),
        fx(.plosive, "Plosive", "喷麦抑制", .dynamics, "Fx|Restoration", false, &.{
            hz("hz", "Low band", 70, 210, 135),                        db("threshold", "Min level", -65, -6, -40),        db("contrast", "Bass excess", -9, 18, 2),
            db("range", "Depth", 0, 36, 18),                           linear("hold", "Hold", "ms", 0, 130, 36),          log("release", "Release", "ms", 6, 220, 32),
            select("listen", "Monitor", "Output|Removed|Low band", 0), select("protect", "Sustain", "Normal|Protect", 1),
        }),
        fx(.prism, "Prism", "三段声场", .space, "Fx|Spatial", false, &.{
            hz("low", "Bass split", 70, 360, 140),         hz("high", "Air split", 1000, 10500, 5200),
            linear("bass", "Low width", "%", 0, 225, 20),  linear("body", "Mid width", "%", 0, 225, 96),
            linear("air", "High width", "%", 0, 225, 115), select("listen", "Monitor", "Output|Low side|Mid side|High side|Change|All side", 0),
            out,
        }),
        fx(.plate, "Plate", "板式混响", .space, "Fx|Reverb", true, &.{
            linear("predelay", "Pre-delay", "ms", 0, 250, 26),                    log("decay", "Decay", "s", 0.2, 14, 2.5),
            select("sync", "Sync", "Free|1/64|1/32 T|1/32|1/16 T|1/16|1/8 T", 0), pct("diffusion", "Diffusion", 84),
            hz("hp", "Low cut", 20, 1800, 150),                                   hz("lp", "Tone", 900, 21000, 11500),
            hz("damp", "Damping", 800, 21000, 8200),                              linear("depth", "Mod depth", "ms", 0, 1.8, 0.31),
            hz("rate", "Mod rate", 0.05, 1.5, 0.39),                              width,
            db("duck", "Ducking", 0, 30, 0),                                      log("release", "Recovery", "ms", 20, 1800, 182),
            mix(21),                                                              out,
        }),
        fx(.carve, "Carve", "频谱侧链", .dynamics, "Fx|Dynamics", true, &.{
            db("threshold", "Key level", -80, 0, -34), db("range", "Depth", 0, 24, 5),             hz("hp", "Low edge", 20, 8000, 170),
            hz("lp", "High edge", 90, 21000, 9800),    linear("spread", "Spread", "st", 0, 24, 5), attack(9),
            release(156),                              stereo,                                     select("listen", "Monitor", "Output|Removed|Key", 0),
            mix(100),                                  out,
        }),
        fx(.@"align", "Align", "多麦时间与极性", .level, "Fx|Tools", true, &.{
            select("mode", "Tracking", "Manual|Learn|Follow", 1),        linear("offset", "Offset", "ms", -12, 12, 0),
            linear("search", "Search", "ms", 0.25, 12, 12),              select("polarity", "Polarity", "Auto|Keep|Flip", 0),
            select("source", "Detect", "Mid|Left|Right|Side", 0),        linear("confidence", "Min corr", "%", 25, 98, 55),
            select("listen", "Monitor", "Output|Sum|Null|Reference", 0), out,
        }),
        fx(.impulse, "Impulse", "卷积混响", .space, "Fx|Reverb", false, &.{
            db("trim", "Wet trim", -48, 24, 0),               select("normalize", "Level", "Unity|Energy", 1),
            linear("predelay", "Pre-delay", "ms", 0, 250, 0), width,
            hz("hp", "Low cut", 10, 1500, 10),                hz("lp", "High cut", 800, 22000, 22000),
            mix(30),                                          out,
        }),
        fx(.rack, "Rack", "组合效果架", .level, "Fx|Tools", true, &.{
            linear("macro1", "Macro 1", "%", -100, 100, 0), linear("macro2", "Macro 2", "%", -100, 100, 0),
            linear("macro3", "Macro 3", "%", -100, 100, 0), linear("macro4", "Macro 4", "%", -100, 100, 0),
            linear("macro5", "Macro 5", "%", -100, 100, 0), linear("macro6", "Macro 6", "%", -100, 100, 0),
            linear("macro7", "Macro 7", "%", -100, 100, 0), linear("macro8", "Macro 8", "%", -100, 100, 0),
            linear("blend", "Path II", "%", 0, 100, 50),
        }),
        fx(.silk, "Silk", "动态去刺", .tone, "Fx|EQ", false, &.{
            db("contrast", "Contrast", 0, 24, 3.1),           db("range", "Depth", 0, 18, 4.5),
            hz("hp", "Low edge", 80, 12000, 3300),            hz("lp", "High edge", 200, 21000, 11400),
            linear("reach", "Context", "st", 1, 12, 2.2),     attack(6),
            release(72),                                      stereo,
            select("listen", "Monitor", "Output|Removed", 0), mix(100),
            out,                                              db("floor", "Floor", -96, -18, -68),
            pct("protect", "Onsets", 72),
        }),
        fx(.near, "Near", "房间消尾", .space, "Fx|Restoration", false, &.{
            log("rt60", "RT60", "s", 0.12, 2.4, 0.58),        db("range", "Depth", 0, 18, 8),
            hz("hp", "Low edge", 40, 9000, 145),              hz("lp", "High edge", 240, 21000, 14500),
            linear("early", "Early", "ms", 20, 120, 48),      attack(14),
            release(11),                                      stereo,
            select("listen", "Monitor", "Output|Removed", 0), mix(100),
            out,                                              db("floor", "Floor", -110, -24, -85),
            pct("protect", "Onsets", 92),
        }),
        fx(.formant, "Formant", "共振峰移位", .tone, "Fx|Pitch Shift", false, &.{
            linear("cents", "Formant", "ct", -2400, 2400, 0),    db("range", "Limit", 0, 24, 14),
            hz("hp", "Low edge", 35, 4000, 145),                 hz("lp", "High edge", 600, 18000, 5400),
            pct("soften", "Smooth", 20),                         log("time", "Follow", "ms", 1, 120, 9),
            pct("match", "Level match", 100),                    stereo,
            select("listen", "Monitor", "Output|Difference", 0), mix(100),
            out,                                                 db("floor", "Floor", -108, -24, -78),
            pct("protect", "Consonants", 100),
        }),
    };
};
pub fn spec(id: Id) *const Spec {
    return &catalog[@backingInt(id)];
}
