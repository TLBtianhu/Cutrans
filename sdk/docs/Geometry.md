# 0.46 · 把绘图区交给同一帧的使用者

假设监看图和外部标尺都宽 840 点，当前从 −0.125 秒看到 9 秒。图内横坐标 630 点处的时间是 `−0.125 + (630 / 840) × 9.125 = 6.71875` 秒。若左边增加一列轨名，时间轴就从轨名右侧开始。即使取景没变，同一点对应的时间也变了。

编辑器知道自己实际画了哪一块。每次作图，按本次画幅和工具设置算一次绘图区。把它随图交给桌面和 MCP。控件位置、滚动裁切和缩放由显示方处理。换尺寸或重排后读新一帧的几何。不要从控件外框、上次的截图或显示标签反推取景。

## 发布实际矩形

`ct_draw` 可以返回 `{output,plot}` 或 `{output,plot,targets}`。下例画布宽 1,680 像素，每个逻辑点占 2 像素。上边 32 点留给标题，横向用整幅。这里展示的是 `plot` 本身。

```json
{"x":0,"y":64,"w":1680,"h":736,"mapping":"linear","a":-0.125,"b":9}
```

- `x,y,w,h` 从**原图左上角**算起，单位为像素。向右、向下为正，允许小数。矩形要完整落在原图内，宽高都大于零，所有数字都要有限。
- `linear` 和 `log` 分别表示线性和对数横轴。`a` 为左端值，`b` 为右端值，必须互异，可以从大到小。对数轴的两个端点均须为正。数值的意义和单位由发布方定义。
- `pick` 仅表示按点拾取，省略 `a,b`。例如透视图上一个点可以对应不同深度的物体。编辑器用绘制时的相机和可见性决定实际命中，必要时用 [targets](Automation.md#编辑器提供的图内目标) 给出候选的稳定键。多条曲线、非单调轴或自定义投影也可以这么处理。
- 每张图可选一个 `plot`。它描述该帧的主要绘图区。其余局部控件用图内目标表示。未发布时没有通用的数值反查。绘图区不会写入作品、VIEW、求值请求或投影。

## 用同一份几何绘制和反查

[Canvas.Plot](../api/Canvas.zig) 使用逻辑点，`value(c)` 把矩形换算为原图像素，`axis()` 为线性或对数横轴返回 [Canvas.Axis](Canvas.md#用同一把尺画图和反查)。下例的编辑器绑定了 [range](Timeline.md)，只用于查看。需要借用外尺时给编辑器写 `"presentation":{"ruler":"external"}`。

```zig
const ct = @import("cutrans");
const Canvas = ct.Canvas;

export fn ct_draw(raw: *ct.CT, _: ct.Value, view: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const b = Canvas.init(c) orelse return null;
    const range = Canvas.TimeRange.read(c, c.get(view, "range"));
    const title = @min(32, b.h / 4);
    const plot = Canvas.Plot{
        .rect = .{ .y = title, .w = b.w, .h = b.h - title },
        .a = range.first, .b = range.first + range.span,
    };
    const axis = plot.axis() orelse return null;
    b.tickAt(plot.rect, axis, c.number(c.request(), "t"), .x, true);
    const targets = b.targets(c) orelse return null;
    return targets.withPlot(plot);
}
```

需要在图内编辑时，`ct_interact` 的 `event.plot` 沿用按下时那一帧的绘图区，单位为原图像素。未发布时省略。`Canvas.Plot.read(c,event)` 把它还原为逻辑点。一次点按跳转可这样实现，编辑器还需声明 `"pointer":true`。示例只用 `position.t` 一个位置字段。

```zig
export fn ct_interact(raw: *ct.CT, _: ct.Value, _: ct.Value, event: ct.Value, gesture: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const reply = c.object() orelse return null;
    if (!c.matches(event, "phase", "down")) return Canvas.TimeRange.endSeek(c, reply, event, gesture);
    const plot = Canvas.Plot.read(c, event) orelse return reply;
    const axis = plot.axis() orelse return reply;
    const at = Canvas.point(c, event);
    if (!Canvas.hitRect(at, plot.rect)) return reply;
    return Canvas.TimeRange.beginSeek(c, reply, axis.unmap(at.x));
}
```

`axis.map(v)` 给出数值 v 对应的逻辑点，`axis.unmap(Canvas.point(c,event).x)` 得到指针横坐标对应的数值。两者都不主动裁切。按下时可以先用 `Canvas.hitRect` 判断是否在绘图区，再把命中的对象和数值留在 [gesture](Gestures.md) 里。使用 `pick` 时 `plot.axis()` 返回 null，改用自己的命中算法。

自带后端或返回音画时，先取 `const out = targets.withOutput(result) orelse return null;`，再调用 `c.put(out, "plot", plot.value(c) orelse return null);`。用 C 时直接填原图像素，`ct_map` 和 `ct_unmap` 的坐标单位由传入的 `CTAxis.start,end` 决定。

在[独立模拟器](Mock.md)中，先用 `--draw` 取得本帧 `plot`。用完全相同的画幅、倍率和视图再跑 `--interact`，把收到的对象作为 `--plot` 参数传入。对本页第一段 JSON，设 `width=1680,height=800,scale=2`，在像素 `(1260,400)` 按下和松开，示例的 `result.position.t` 应为 6.71875。实际运行时由宿主保管按下帧，MCP 调用者无需填写这个参数。

## 桌面与 MCP

[GUI](Workspace.md#共用主视图状态) 的 `{"kind":"ruler","align":"monitor"}` 与当前监看编辑器共享横坐标。让标尺和画面位于同一列，并绑定同一份取景、同一位置字段。没有内边距的编辑器可直接使用整个原图宽度。外尺的数值范围由 GUI 绑定给出。若请求共用横轴，图内发布的两个端点应与取景一致。要显示独立的一把尺，请用 `align:"control"`。拾取图没有可复用的横轴，请选独立尺、自绘或隐藏。

- 桌面脚本 `targets:` 里的 `plot` 用**窗口逻辑点**，已经过图像放置变换。原生的 `transport/ruler`、`transport/waveform` 和带绘图区的画面均可查。用完整绘图区做映射，再用 `visiblePixels` 和 `occludedPixels` 判断落点能否操作。详见[自动化](Automation.md)。
- MCP 的 `observe` 和 [frame.targets](Frames.md#按需查图内目标) 保留 `plot` 的**原图像素**。裁片、缩略图、目标过滤和翻页都不改变它。需要桌面画面时，用 `frame.watch` 和 `frame.list` 取得对应帧号。读到的帧不授予交互权。发送 `pointer` 时要用这条连接自己的 `observation` 和原图坐标。
- 对任一入口，在同一坐标系内，横坐标 X 对应的比例为 `u = (X − x) / w`。线性轴的值为 `v = a + (b − a) × u`，反过来 `u = (v − a) / (b − a)`。对数轴对 a、b、v 先取自然对数再用同一公式，求出对数值后取指数。两种轴最后都用 `X = x + w × u` 换回坐标。标签可按显示精度缩短，计算保留原值。
- 绘图区的右端和下端描述几何边界。画面事件必须落在 `[0,width) × [0,height)`。绘图区恰好到图边时，靠内取样并按实际落点计算期望值。精确设置右端值可以直接改位置。

例如在上述原图上取横向四分之三，X 为 1,260 像素。在 840 点宽、左边贴齐窗口的桌面上就是 630 点。换成窄窗时只需读取新绘图区。

```python
# r 来自自己的一次 observe，scope 包含 space、observer 和 viewId。
p = r["plot"]
assert p["mapping"] == "linear"
x, y = p["x"] + .75 * p["w"], p["y"] + .5 * p["h"]
expected = p["a"] + (p["b"] - p["a"]) * (x - p["x"]) / p["w"]
if r.get("pointer") and not r.get("preview"):
    for phase in ("down", "up"):
        c.call("pointer", **scope, observation=r["observation"], phase=phase, x=x, y=y)
```

只有编辑器把点按定义成跳转时，才可把读取到的位置与 `expected` 比较。点到增益推子时，同一个横坐标可能只是用来选择轨道。
