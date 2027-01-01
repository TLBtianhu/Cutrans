# 混音与分轨

[混音器](plugin.zig)按同一条内容时间线接收 [SDK 音频协议](../../../sdk/docs/Audio.md)里的信号。推子显示单位、选中、声场观察平面和临时监听开关由视图保存。增益、声像和路由属于作品。

## 区分监听和作品输出

在[推子](../ct.mixer.faders/plugin.zig)、[路由矩阵](../ct.mixer.matrix/plugin.zig)和[空间声场](../ct.mixer.spatial/plugin.zig)里点 M 可暂时静音，点 S 可独听一条或多条输入轨。编组推子的 M 暂时关闭该组的声音。三个编辑器在同一视图的同一现场共用这些开关。点「复位 M/S」可以一次清除所有页的监听设置。另一位观察者、下游合成和分轨导出的声音保持原样。[分轨编排](../ct.tracks.editor/plugin.zig)的「只听当前轨」跟随本视图选中的音轨，未选轨时静音。

属性面板里的「输出静音」和「输出独奏」分别写入作品的 `mute` 和 `solo`。只要至少一轨启用了输出独奏，作品就只输出启用独奏的轨道。静音的轨道或编组即使被选中独听也听不到。选定「输出组」会改变作品的 `stem`，让下游与导出只得到该编组的声音，绕过主推子。清空输出组选项可恢复主总线。

例如在推子里独听键为 `lead` 的输入轨，切到矩阵后仍会听到它。用 MCP 挂接同一个具名视图时，可以直接读写 [monitor 实例](../ct.mixer.monitor/plugin.json)。下例的 `scope` 含 `space`、`observer` 和 `viewId`，`i` 是正在编辑的混音合成号。

```python
v = c.call("view.attach", **scope)
monitor = {"type": "ct.mixer.monitor/listening",
           "value": {"mute": [], "solo": ["lead"], "groups": []}}
c.call("view.update", **scope, generation=v["generation"], states={"monitor": monitor})
c.call("playback.start", **scope, id=i, editor="ct.mixer.matrix/main", t=0)
```

`mute` 和 `solo` 存输入轨键，`groups` 存暂时静音的编组键。三者都按对应数组的 `$id` 定位，重排和改名不改变开关指向。只统计仍存在的键。删掉最后一条独听轨后，其余轨会恢复试听。用图内目标点击时，键为 `/tracks/@lead`，动作为 `monitor-mute` 或 `monitor-solo`。编组静音用 `/groups/@组键` 和 `monitor-mute`，复位用 `/monitor` 和 `monitor-reset`。

## 沿一块声音读源码

1. [输入](Inputs.zig)先按处理器的历史与前瞻扩展窗口，只有相同音源、成员和采样窗口才共用一次读取。插入链按整份声道布局处理，之后才取出指定通道。处理器已经对齐内容时间，混音不会按前瞻帧数再平移一次。
2. [自动化](../../shared/mixer/Automation.zig)分别取增益和位置曲线。顺播用两个独立游标，只走过一次有序关键帧。编辑时先查找当前时刻，再分别查找两条曲线的左右端点。给增益曲线添一点不会切断声像曲线。
3. [空间声像](../ct.pan/plugin.zig)负责默认扬声器位置和单声源的各路权重。默认立体声时，横坐标从 −1 移到 1，两路权重的平方和保持为 1。已有左右两路的立体声输入用左右平衡。明确指定输出声道时直接接线。
4. [路由](../ct.route/plugin.zig)先把编组、发送与侧链依赖排序，避免读到还没算完的组。静音或不通到输出的支路可省掉，真正控制压缩器的侧链仍要取。[监听开关](../../shared/mixer/Monitor.zig)按这次调用的行序生成额外静音标记，交给 [ct_mixer_monitor](Measure.h)。普通观察在混音时同时取峰值。连续监听使用同一混音计算，传入 `signal=audio` 时只返回音频，跳过表头和绘图。
5. [分轨导出](Actions.zig)先计算完整混音，固定这一帧的检测增益后逆序推导每条输入轨的贡献。每条轨单独做一次压缩会改变检测输入，再相加时声音可能不同。每条输入轨得到一份 32 位浮点 WAV。每块最多 16,384 帧，轨道或声道多时会缩短，动作可取消。

在「分轨 WAV」选择导出到目录时，各轨同时计算，逐块写入文件。可以一次导出最长 24 小时的区间。单个文件超过 RIFF 的 32 位长度范围时使用 RF64，接收端也要支持这种大文件格式。文件名前加轨道序号，轨名中的斜杠、反斜杠、冒号和控制字符换为下划线，过长的轨名会截短。导出不会更新作品里的「分轨快照」。

需要在作品里保留并引用分轨时，选择生成素材，再采纳后台任务。此时所有轨的样本总量上限为 256 MiB。估算字节数时，把采样率乘以秒数，四舍五入到完整帧，再乘以输出声道数、轨道数和每个样本的 4 字节。

## 作为库接入

`ct.pan` 的 [build.json](../ct.pan/build.json) 指定 `portable64`。它只依赖明确宽度的标量和连续缓冲区，同一份位码可交给支持该约定的接收端。调用方清单在 `requires` 和 `link` 中都列出 `ct.pan`，函数签名见 [Pan.h](../ct.pan/Pan.h)。所有缓冲归调用方，失败时丢弃本次输出。

```zig
extern fn ct_pan_weights(weights: [*]f64, point: [*]const f64, speakers: ?[*]const f64, channels: i32, stereo: i32) i32;

fn stereoAt(x: f64) ?[2]f64 {
    const point = [_]f64{ x, 0, 0 };
    var weights: [2]f64 = undefined;
    if (ct_pan_weights(&weights, &point, null, 2, 1) == 0) return null;
    return weights;
}
```

自定布局传 `stereo=0`，每只扬声器依次占 3 个 `f64`，按 x、y、z 排列。对 N 个输出，扬声器数组应有 3N 个数，权重数组应有 N 个数。N 取 1 到 1024。坐标的每一项都在 [−1, 1] 内。声源与多只扬声器重合时，这些扬声器分享功率。

[ct.route](../ct.route/Route.h) 和 [ct.duck](../ct.duck/Duck.h) 使用目标平台 ABI，需按平台构建。混音台与分轨时间轴的字体、形状和渐变集中在 [Apple 适配器](../../shared/mixer/platform/Apple.zig)，目前这些画面的交付包需要 macOS。用公开 SDK 独立编译时，把 `src/ct.mixer`、[shared/mixer](../../shared/mixer) 和 [shared/tracks](../../shared/tracks) 放在同一项目下，保留这三条相对路径。打包器按 [build.json](build.json) 的 `modules` 找到共用源码。核对包依赖时，用 `--lib` 给出 `plugin.json` 的 `requires` 里列出的包目录及它们的依赖。

## 用画面中的目标拖动推子

`ct.mixer.faders/main` 的观察结果附有[图内目标](../../../sdk/docs/Automation.md)。主推子用 `/masterDb`，输入轨和编组使用各自的稳定键，例如 `/tracks/@lead/gain` 和 `/groups/@voice/gain`。在同一张原图上，取 `action=drag` 的手柄中心按下，拖到相同键下 `action=set-minus6` 的刻度中心，松手后应为 −6 dB。手柄挡住的刻度不列出。若已切到倍率显示，目标的 `unit` 为 `×`，−6 dB 的 `value` 约为 0.5012。手势仍通过观察图编号提交。
