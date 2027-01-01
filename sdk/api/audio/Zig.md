# 用 Zig 接音频

从 `@import("cutrans").audio` 使用[公开音频接口](root.zig)。[音频约定](../../docs/Audio.md)定义时间、声道、分轨和处理器的语义，Zig 和 C 包可以互相调用。这里的 `c` 是 `ct.Call{ .raw = raw }`，下面把音频模块简写为 `a`。

## 先读一个完整窗口

假设合成清单声明 `requires: ["ct.media"]`、`projection: "ct.audio"` 和一个必选的 `source` 引用，格式是 `ct.audio`，时间关系为 `identity`。以下插件会读取同一时刻的样本，把每个声道的电平减半。

```zig
const ct = @import("cutrans");
const a = ct.audio;

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const w = a.window(c, c.request()) orelse return c.fail("音频窗口无效");
    const source: u64 = @intFromFloat(c.number(values, "source"));
    const input = a.takeAudio(c, source, w) orelse return c.fail("来源音频无效");
    const count = @as(usize, w.frames) * input.channels;
    const pcm = c.buffer(a.size(w.frames, input.channels)) orelse return c.fail("无法分配输出");
    const dst: [*]f32 = @ptrCast(@alignCast(pcm.bytes.ptr));
    for (input.samples.?[0..count], 0..) |sample, i| dst[i] = sample * 0.5;
    return a.value(c, pcm.value, input.channels, input.latency) orelse c.fail("无法交付音频");
}
```

`a.takeAudio` 先用 `w.request(c)` 创建仅含 t、rate、frames 的请求，再读取来源，最后用 `a.read(c, audio, w)` 验证声道、字节数、时延和有限数。要在请求中指定其他选项时，把这三步分开。窗口以帧为单位，`a.size` 返回字节数，0 表示无效。结果中的时延是已经补偿的前瞻量。直接处理对应的样本，不要再挪动起点。

## 连接处理器

在 `requires` 声明 `ct.processor`。调用[处理器接口](processor.zig)无需另外声明 `link`。

1. 用 `a.processorRead(c, id)` 借用处理器，或用 `a.handle(c, resource)` 验证已经读到的资源。构造 `a.Slot` 数组。旁通的槽位只需写 `.{ .bypass = 1 }`，无需读取处理器或侧链。
2. 用 `a.plan(slots, target, stages)` 计算扩展窗口。返回值用于主输入，`stages[i]` 用于第 i 级的侧链。没有侧链时可以传 null。任何失败都要停止使用这次结果。
3. 读取扩展窗口和各级侧链，把侧链写进相应槽位的 `sidechain`。用 `a.chainAudio(c, slots, target, input)` 直接得到音频值。已有独立输出缓冲时可用 `a.process(slots, target, input, result)`，其中 result 是长度恰好为 `target.frames × input.channels` 的 `[]f32`，成功时返回总时延。
4. 自己发布效果器时，用 `a.Processor` 描述采样率、声道、历史、前瞻、侧链及回调。通过 `a.publish(c, &object.base, cost, release)` 发布。把描述符放在自有内存中，发布失败由调用者释放，成功后由宿主最终调用 release。处理回调必须写满 `a.Block.output`，返回 1 表示成功。

遇到长历史，可用 `a.recall(c, "voice", w, source, a.takeAudio)`。[窗口缓存](recall.zig)只保留自有样本。不同来源或成员要用不同的键，同一键的下一次读取会令前一份借用失效。自定义回调的类型是 `fn (ct.Call, Context, a.Window) ?a.PCM`，Context 与传入的第四个参数类型一致。上游必须在拆块、整段、跳转时提供相同样本，缓存可在任意两次调用间丢失。

## 分轨和曲线

- [分轨接口](tracks.zig)依赖 `ct.multitrack`。生产者调用 `a.tracksSelect(c, "/tracks", rows, keys)`，随后按返回顺序用 `c.byKey` 读取相应行。用 `a.trackValue(c, row, audio, "stereo")` 组装轨道，再用 `a.multitrackValue(c, tracks, w, additive)` 交付。additive 是布尔值。
- 消费者用 `a.multitrackRead(c, source, w, keys)` 读取选中轨道。keys 为空数组时取全部，null 表示错误。仅当调用 `a.multitrackMix`、`a.mixAdd` 或 `a.mixAligned` 时还需将 `ct.multitrack` 列入 `link`。
- 调用 `a.curveValue(c, points, "x", seconds, fallback)` 或 `a.curveSample(keys, seconds, fallback)` 时，把 `ct.curve` 同时列入 `requires` 与 `link`。前者读取对象行，后者接收严格按时间递增的 `[]const a.CurveKey`。例如 `.{ .t = 0, .value = 10, .ease = .in }` 表示从第 0 秒开始按平方曲线走向下一个点。
