# 一句台词生成一段声音

`ct.speech` 只声明 `ct.speech.synthesis` 的入口 `ct_synthesize`。发声插件和分段配音都直接依赖它，彼此可以独立安装。语音识别是另一项工作。没有模型、声库、参考录音或识别器也可以提供发声功能。

## 提供者

下面这个包用短音验证交付。把清单存为 `pulse/plugin.json`，将代码存为 `pulse/plugin.zig`。在 SDK 根目录运行 `python3 -B pack.py pulse demo.pulse.cti --lib deps/ct.speech`。

```json
{
  "abi":49, "name":"demo.pulse", "title":"短音试验",
  "requires":["ct.speech"],
  "implements":{"ct.speech.synthesis":{"args":{"type":"object","fields":{}}}}
}
```

```zig
const ct = @import("cutrans");
const std = @import("std");
const Say = ct.Function("ct.speech.synthesis", "ct_synthesize",
    fn (*ct.CT, ct.Value, ct.Value) callconv(.c) ct.Value);

comptime {
    Say.implement(&synthesize);
}

fn synthesize(raw: *ct.CT, request: ct.Value, options: ct.Value) callconv(.c) ct.Value {
    const c = ct.Call{ .raw = raw };
    _ = options;
    const text = c.slice(c.get(request, "text")) orelse return c.fail("缺少台词");
    if (text.len == 0) return c.fail("台词为空");
    const out = c.object() orelse return null;
    const buf = c.buffer(1600 * 2) orelse return null;
    for (0..1600) |i| {
        const x: i16 = if (i % 40 < 20) 1200 else -1200;
        std.mem.writeInt(i16, buf.bytes[i * 2 ..][0..2], x, .little);
    }
    c.put(out, "pcm", buf.value);
    if (!c.putNumber(out, "rate", 16000) or
        !c.putText(out, "recipe", "demo.pulse 400 Hz")) return null;
    return out;
}
```

`request` 是一次调用的一句台词。`text` 为去掉首尾空白的非空 UTF-8 文本，最多 1000 个 UTF-16 代码单元。语言提示 `language` 如 `zh-CN`，空串表示未指定。`from`、`to` 是这一句在整个任务进度中的起止比例，范围 0 到 1。耗时实现按这个区间报告进度，检查 `c.cancelled()`。失败时用 `c.fail` 说明问题并返回空。

`options` 由所选提供者的 `implements` 中的 `args` 校验。音色、语速、参考素材、模型等专属参数都由该提供者声明。需要附件时按[资源约定](Resources.md)读取。空的资源选择表示未选，需要自动选择时请单独声明并说明规则。

成功时返回一个对象。以上短音共 1600 帧，按 16000 Hz 播放正好 0.1 秒。

| 字段 | 约定 |
| --- | --- |
| `rate` | 整数采样率，8000 至 192000 Hz。 |
| `pcm` | 用 `c.buffer` 创建的非空字节缓冲。每帧一个小端有符号 16 位样本，单声道，不带文件头。帧数等于字节数除以 2，最长 600 秒。 |
| `recipe` | 非空 UTF-8 字符串，由实现记录实际使用的参数和资源标识，可含摘要。不要写入本机路径或凭据。 |

## 使用者

后台动作在 `args` 同级声明 `"capability":"ct.speech.synthesis"`。按[动作选择](Capabilities.md)查询候选与各自参数。例如分段配音的 `synthesize` 动作参数可写成 `{"provider":"demo.pulse","options":{}}`。按需要用片段键 `segment` 指定一句，留空时整批使用同一组参数。配音逐句构造 `request`，沿用上面的 `Say` 声明，将动作参数里的 `options` 原样传给所选提供者。

```zig
const say = Say.selected(c) orelse return c.fail("发声插件不可用");
const take = say.invoke(.{ request, c.get(args, "options") }) orelse return null;
```

配音检查返回值，给样本加 WAV 文件头。采纳时把素材号 `asset`、提供者包名 `provider` 和原样的生成记录 `recipe` 一同写入片段。播放只读已采纳的 WAV。仅在动作中使用的提供者和资源不成为作品依赖，两个记录字段都按普通文本保存。
