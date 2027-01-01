# 0.49 时间范围、取景和控件依赖

画一条 10 秒的时间线，游标在第 6 秒，就应该落在绘图区宽度的 60% 处。只看第 5 到 7 秒时，同一个游标在正中间。改变的是这位观察者的取景。求值仍用原来的内容时间，其他作者的窗口和作品都保持原样。

## 让标尺、画面和指针共用时间范围

[Timeline.h](../api/Timeline.h) 中的 `CTTimeRange` 用 `first` 表示可见起点，`span` 表示可见时长，两者都是秒。使用有限数值和可区分的左右端点，时长必须大于零。可见区间为 `[first, first + span)`，游标越过右边界时翻到下一页。合成可以没有固定长度。

在清单的 `requires` 声明 `ct.timeline`，再把下列片段放进 `editors.<键>`。字段 `range` 由 [bindings](Editor.md) 注入，不要在私有 Schema 里重复定义。示例假定目标合成有[轨道和片段](Objects.md)两个对象数组。

```json
{
  "bindings":{"range":{"type":"ct.timeline/range","instance":"timeline"}},
  "schema":{"type":"object","fields":{
    "track":{"type":"local","title":"轨道","target":"/tracks"},
    "clip":{"type":"local","title":"片段","target":"/tracks/{track}/clips"}
  }},
  "tools":["clip"]
}
```

[ct.timeline](../deps/ct.timeline/plugin.json) 定义的范围默认从 0 秒开始，可见 10 秒。起点允许 −10⁹ 至 10⁹ 秒，时长允许 0.001 至 10⁶ 秒。插件可选用不同的本地字段名。判断是否共享同一份范围，先核对是否为同一具名视图的同一层，再看实例名。要增加独立的概览，给它单独的实例名，比如 `overview`。

出厂 GUI 根据当前编辑器的 [presentation.ruler](Editor.md#谁来画标尺) 决定是否加外尺。自己画主尺时声明 `"self"`，需要外尺时声明 `"external"`，只需要播放条时声明 `"transport":true,"ruler":"none"`。播放条和外尺可分别启停，省略规则见[工作区](Workspace.md)。绑定只决定取景，无法说明一张图上是否已经有尺。要让两根横轴共用准确的刻度范围，随本帧发布 [plot](Geometry.md)。当前时刻属于 `position.t`，范围属于实例。单次观察请求即使指向别处，也不要在绘制回调里自动改变范围。没有时间轴的编辑器可以完全省略这些声明。

从 [具名视图](Views.md) 修改取景时，在 `view.update` 中传以下 `states`。其他实例保持原样。读后修改请带上读取时的 `generation`。

```json
{"states":{"timeline":{"type":"ct.timeline/range","value":{"first":33,"span":15.799}}}}
```

在绘制和交互回调里读取已经解析的值。下例中 `plot` 是扣除轨名及留白的绘图区，单位是逻辑点。所有刻度、波形和指针共享这个绘图区。

```zig
const range = ct.Canvas.TimeRange.read(c, c.get(view, "range"));
const axis = range.axis(plot);
const cursor_x = axis.map(c.number(c.request(), "t"));
const picked_time = axis.unmap(pointer.x);
```

缩放后按原字段返回新范围。例如把指针处的时间固定在原来的横坐标，时长缩短一半。手势开始时保留按下位置、取景和对象键，拖动时从同一起点计算，松手时才提交。

```zig
const next = c.clone(view) orelse return null;
const zoomed = range.zoom(picked_time, @max(0.001, range.span / 2));
c.put(next, "range", zoomed.value(c) orelse return null);
c.put(reply, "view", next);
```

- `range.fit(begin,end)` 取景到指定区间。空区间、反向区间或非有限输入保留原取景。
- `range.pan(delta)` 平移指定秒数。`range.page(t)` 按当前起点和跨度翻页，包括负时间。两者都返回新值，由调用者决定何时应用。精确的小数起点不受显示标签的取整影响。
- 在标尺内按下时返回 `ct.Canvas.TimeRange.beginSeek(c,reply,picked_time)`，会把拾取的秒数放入这次手势的 `seekTo`。后续事件返回 `ct.Canvas.TimeRange.endSeek(c,reply,event,gesture)`，仅在松开时提交 `position` 给具名视图。想区分点按和拖动，可在按下时自行把 `seekTo` 和起点写入手势，拖动超过阈值时改为平移取景。
- 在变速谱面中，起点和终点分别按速度表换算成拍，显示和拾取共享同一拍轴。缩放时如需保持某一拍不动，先在拍轴上缩放，再将两端分别换算回秒。
- 使用 C 接口时，`ct_time_axis`、`ct_time_fit`、`ct_time_zoom`、`ct_time_pan` 和 `ct_time_page` 对应上述几何运算。`ct_map` 和 `ct_unmap` 均不自动裁剪。图内坐标见[画布](Canvas.md)。

## 控件的上级由哪个字段决定

上例把 `clip` 排在工具条首位。它的 `local.target` 要先读同级的 `track`，因此工具条先排轨道，再排片段。多层引用从最上层开始，同一个上级只放一次。窄窗口折叠时，留在首行的片段选择总能在前面找到轨道。展开「更多」查看放不下的其余工具。`tools:[]` 仍表示在画布内自行提供工具。

[member.source](Projection.md) 写同级字段名时依赖同一表单里的 ref，写 `/source` 时指向合成根里的 ref。后一种情况应在合成属性中选来源，编辑器不会把作品字段复制到视图。候选仍由 [candidates](Objects.md#查询表单候选) 按真实路径和当前上级选择计算。切换上级后重新查询，即使旧选项和新选项同名同键也要明确重新选择。自定义布局中只在特定条件下显示一项工具，另用 [when](Interface.md#只显示有关的参数) 表达。

## 时间的来源

- 按秒定位的两端使用内容时间。引用者在求值和定位时使用同一个映射。截取和变速按映射层次处理一次。仅在取 PCM 或在固定帧率监看器中选帧时换成离散下标。保留负时间，固定帧率的帧 i 覆盖 [i / fps, (i + 1) / fps)。
- 谱面用拍表示事件。变速时从每段起点累计秒数，事件开始和结束分别换算。以发声时长为单位的控制点要先求实际秒数再转回拍，不能直接乘书面拍长。
- 小节线作为对照时由编辑器视图持有。对于固定速度，首个小节的第一拍落在局部 origin 秒，逻辑第 b 拍的时刻为 origin + b × (60 / bpm)，b 从零算。显示的小节和拍从 1 算。改变原点只移动刻度，不移动内容。拍网格不能代替引用映射或作品自己的变速表。
- 吸附只作用于明确移动的锚点。按下、取消、刷新和只读复核都不量化。按小节提交的显式动作应携带所用速度、原点和拍号，或直接提交目标秒数，避免执行结果依赖哪位观察者打开了窗口。
