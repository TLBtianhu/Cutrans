# 谱面和歌声中的时间

在插件的 `build.json` 把 `modules.tempo` 指到 `../../shared/timing/Tempo.zig`，可参考[歌声编辑器](../../src/ct.singing.editor/build.json)。[谱面](../../src/ct.score.sheet/build.json)和[卷帘编辑器](../../src/ct.score.sheet.editor/build.json)都通过 [Roll.zig](Roll.zig) 引入同一个模块，在各自的调用中用 `@import("roll").tempo` 读速度表。速度表只读初始 `bpm` 和按 `beat` 严格递增的 `tempos`。变速点的拍数要大于零，各段速度都要大于零。每拍是一个四分音符。

```zig
const tempo = @import("tempo");
const clock = try tempo.Clock.read(allocator, c.raw, values);
defer clock.deinit(allocator);
const on = clock.seconds(beat);
const off = clock.seconds(beat + duration);
const cursor = clock.beats(t);
```

本地第 0 拍是第 0 秒。负时间按初始速度反推。每个变速点记录起拍、由前段累积的起始秒数和新速度。段内每拍时长为 `60 / bpm` 秒。查询从该段起点计算，变速点属于新段。用双精度数保留拍数和秒数，音符跨段时要分别查两个端点。卷帘用秒数判定 `on ≤ t < off`，只在画位置时把秒换成拍。视图的左端和跟随翻页都不会改变声音。

在卷帘上点空白处新建音符时，用视图把指针位置换成拍。移动已有音符时，先把指针相对按下点的水平位移换成拍数，叠加到原起拍后吸附到网格。改时值则从原结束拍起算。这样从音符中部抓住向右拖四分之一拍，音符也只向右移四分之一拍。

例如第 1 拍从 120 BPM 改成 60 BPM。第 0 拍到第 2 拍共 1.5 秒。歌声弯音点 `at` 是该音符实际发声区间内的相对位置，忽略辅音提前量。中点在 0.75 秒，即第 1.25 拍。若后一个音把前一个音截短，用截短后的秒长计算。鼠标落在拍轴上时先换成秒，再求区间内的比例。由谱面生成歌声时，初速和每个变速点都要在歌声支持的 20 到 400 BPM 范围内。超出范围就提示具体位置，保持原有歌声不变。

演奏按谱面投影里的 `on`、`off` 秒数发音，松键余音从 `off` 开始。分轨引用同一谱面时按稳定路径区分轨道，每条轨的来源时间都沿用演奏的本地秒数。外层剪辑或混音的起点由该引用者处理。读取 PCM 时才按 [SDK 音频约定](../../../sdk/docs/Audio.md) 对请求起点舍入，逐帧时间取 `(first + i) / rate`。其中 `first` 是窗口第一帧的绝对下标，`i` 是窗口内从零开始的下标，`rate` 是每秒帧数。窗口可从负数开始，分块、跳转和整段采样应给出相同的声音。
