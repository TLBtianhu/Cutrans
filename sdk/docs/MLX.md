# 语音识别与共享 MLX

字幕插件依赖 `ct.speech.asr`，用它把录音转成文字，或给已有文稿标上时间。识别插件自己声明并借用 `ct.mlx`。只要识别插件的公开函数保持一致，更换其计算后端后，字幕插件原来的 CTI 仍可使用。运行时按新依赖准备代码和实例。

把台词读成声音使用另一份[发声接口](Speech.md)。`ct.speech` 只声明该接口。发声插件如需听写参考录音，再直接依赖 `ct.speech.asr`。例如 `ct.speech.gsv5` 在录音缺少逐字稿时调用识别，已有逐字稿时直接合成。

## 从字幕调用识别

在清单的 `requires` 里写入 `ct.speech.asr`。识别插件与调用者可共用以下[函数声明](Calls.md)。`c` 是本次字幕动作的 `ct.Call`。

```zig
const ct = @import("cutrans");
const Lines = ct.Function("ct.speech.asr", "ct_speech_lines",
    fn (*ct.CT, [*]const f32, usize, f64, ct.String, c_int, c_int, c_int,
        ct.Value, f64, f64) callconv(.c) ct.Value);

fn transcribe(c: ct.Call, samples: []const f32, start: f64, script: ct.Value) ct.Value {
    const lines = Lines.dynamic(c) orelse return c.fail("缺少 ct.speech.asr");
    return lines.invoke(.{ samples.ptr, samples.len, start, "auto", 0, 18, 1, script, 0, 1 });
}
```

传入单声道 48 kHz 浮点样本和帧数。`start` 表示首帧所在的秒数。语言可用 `auto`、`zh`、`en`、`ja`。紧随其后的三个整数依次控制是否按演唱处理、每行宽度和是否整理句尾标点。宽度按全角字符计算，限制在 4 到 200。传 `script=null` 时听写录音，传字符串数组时按文稿逐行对齐。最后两个数指定本次识别在整个任务中的进度区间，单独识别用 0 到 1。

成功时返回行数组，每行含 `text`、`start`、`end`、`unsure` 和 `words`。每个词含 `text`、`start` 和 `end`。行和词的时间都已加上首帧的起点，单位为秒。`unsure` 表示需要人工复核。失败时返回空值并报告原因。

## 从识别借用设备

识别插件声明 `"requires":["ct.mlx"],"link":["ct.mlx"]`，打包时用 `--lib /path/to/ct.mlx.cti` 提供计算库。运行时安装包含原生库和设备附件的完整包。以下片段里的 `c` 属于识别插件。两个 `linked(c)` 都绑定到同一份 MLX 调用上下文，`invoke` 自动传入它。

```zig
const Borrow = ct.Function("ct.mlx", "ct_mlx_borrow",
    fn (*ct.CT) callconv(.c) ?*anyopaque);
const Release = ct.Function("ct.mlx", "ct_mlx_release",
    fn (*ct.CT, *anyopaque) callconv(.c) void);

const borrow = Borrow.linked(c) orelse return error.MissingMLX;
const release = Release.linked(c) orelse return error.MissingMLX;
const ticket = borrow.invoke(.{}) orelse {
    if (c.cancelled()) return error.Cancelled;
    return error.DeviceUnavailable;
};
defer release.invoke(.{ticket});
// 在借用期间使用 ticket。访问识别插件自己的文件仍用 c。
```

上下文、入口地址和票据只在本次调用内使用。无需推理的分支可在借用之前直接返回。发生错误或取消时，同样先结束本次模型操作，再归还设备。MLX 库函数的参数和长度限制见[运行实例](Instances.md)。

## 设备池归谁管

同一份 MLX 原生库的使用者共用分配器。缓存上限、热用期间的复用、空闲和压力收缩由库包处理，遵守已有的更低上限。模型使用者只管理自己持有的权重、会话及计算过程。一个模型归还时仍可能有别人在用设备，不应顺手清空整个池。宿主负责提供实例、借用和回收通知，无须了解模型名称和设备算法。

使用 `c.call("runtime.resources", instances={"provider":"ct.mlx"})` 查看 `entries[].pool`，按[计量示例](Metering.md)续页。这是提供者通过 `CTMemory.reportPool` 上报的最近一次采样，单位是字节。未采样时为 `null`。MLX 在实例创建、借用归还和收缩后采样。在借用期间可用 `ct_mlx_memory` 获取实时读数。

|字段|读法|
|---|---|
|`activeBytes`|库仍在使用的缓冲，可能包含其他实例已单独登记的权重|
|`idleBytes`|库已收回、保留给后续计算的空闲缓冲|
|`reclaimableBytes`|空闲缓冲中可通过收缩归还的部分|
|`reports`|这份实例已上报的次数|

例如 MLX 的空闲缓冲都可以清理，实例分配器 `m` 调用 `m.reportPool(m, active, idle, idle, 5000)`。这表示最后一个借用者归还后，若仍有空闲缓冲且约 5 秒内无人再用，可以调用该实例的收缩函数。收缩不会主动销毁仍在使用的模型。资源压力可触发提前收缩。

这组读数与宿主分配器的计费可能重叠，不能相加估算进程占用。验证时同时观察计算结果、再次借用的耗时、归还和收缩时的采样，以及系统记录的进程实际占用。最后一个使用者退出后，驱动和系统分配器仍可能保留页面。
