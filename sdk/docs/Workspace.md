# 0.49 · 自己定义编辑空间

新建 `plugin.json` 和 `plugin.zig`，两份都放在自己的包目录。下面这个 GUI 没有工具栏，只有两块可同时编辑的画面。可以保留已有首页，也可以在返回的对象上设置 chrome 为 false 隐藏编辑空间上方的应用栏。首页依然能独立管理环境和安装入口。

```json
{"abi":49,"name":"example.pair","title":"双屏","services":["gui"],"uses":["canvas"]}
```

```zig
const ct = @import("cutrans");

export fn ct_service(raw: *ct.CT, _: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const ui = c.workspace();
    const before = c.object();
    const after = c.object();
    c.put(before, "t", c.num(0));
    c.put(after, "t", c.num(1.5));
    const split = ui.row(&.{
        ui.surface("before", "pair", "left").text("cursor", "t").put("position", before),
        ui.surface("after", "pair", "right").text("cursor", "t").put("position", after),
    });
    return ui.root(split, .{ .route = "pair" });
}
```

在空配置中要先安装画布提供者。用 [pack.py](../README.md) 构建，安装后在启动桌面的终端执行 `export CUTRANS_PROVIDERS='{"gui":"example.pair"}'`。如需同时指定画布，在[同一个对象](Availability.md)中加上 `canvas` 选项。选中一份有图像投影的合成，随后用另一条连接挂接 pair 的 left 或 right 视图改游标。详见[独立观察面](Surfaces.md)。只显示结果时可不指定 editor。要直接编辑，填写该合成支持的编辑器标识。

## 用 Zig 组合控件

[Workspace.zig](../api/Workspace.zig) 把节点直接写入本次服务调用的返回值。用 `ui.node(.monitor)` 生成一个控件，`ui.row(&.{ ... })` 或 `ui.column(&.{ ... })` 决定布局。循环生成子项时先建 `const row = ui.node(.row);`，随后对每个子项调用 `row.add(child);`。要继续写属性，用 `.text("text", "合成")`、`.number("width", 320)`、`.flag("selected", true)` 或 `.put("layout", form.value)`。构造出的节点只在本次调用内有效。

| 目的 | Zig 写法 |
|---|---|
| 说明文字 | `ui.label("合成")` |
| 切换当前窗口的局部状态 | `ui.link("desk.edit", "调节", "edit")` |
| 让 GUI 在下一次求值时处理事件 | `ui.event("desk.more", "更多", "expand")` |
| 走编辑空间的公共命令，空参数用 null | `ui.command("desk.undo", "撤销", "undo", null)` |
| 同时挂接一个独立视图 | `ui.surface("before", "pair", "left")` |
| 输出 GUI | `ui.root(tree, .{ .spacebar = true, .openRoute = "edit" })` |

属性树按[表单约定](Interface.md)组合。下面的函数用在提供 `schema` 的包内，只处理 `demo.dial`。该合成声明了 `/amount` 的上下界和自己的编辑器。其他目标应返回其自身的布局或自动表单。界面布局依赖目标的公开声明，无需读取作品逻辑。

```zig
fn dialPanel(c: ct.Call) ct.Value {
    const ui = c.workspace();
    return ui.layout(ui.group("刻度", &.{
        ui.canvas("demo.dial/main", 152),
        ui.field("/amount", .slider),
        ui.node(.action).text("name", "set"),
    }));
}
```

可直接试跑[三项服务都由 Zig 提供的小工作台](../example/demo.desk/plugin.zig)。一份布局在宽窗口内把监看、时间尺和播放条组合在左侧，属性固定在右侧。窄于 760 点时保留监看和属性，按上下排列。在 SDK 根目录运行以下命令，把 width 从 700 换成 900 可看到两个布局。

```sh
python3 -B mock.py example/demo.desk --service gui --input '{"width":700,"height":620,"id":1,"route":"edit","event":"","dark":false}'
```

## 共用主视图状态

GUI 服务返回值的 `bindings` 按控件指定读写哪些字段。给 `ui.root` 的输出用 `c.put` 添加这一项即可。出厂 GUI 针对时间内容返回的绑定如下。

```json
{"bindings":{
  "monitor":{"type":"ct.gui/desk","instance":"desktop","aspect":"aspect","source":"source"},
  "transport":{"type":"ct.timeline/range","instance":"timeline","origin":"first","extent":"span","position":"t"}
}}
```

`monitor` 和 `transport` 均可省略。未绑定的控件只使用窗口本地的设置，不从共享位置猜测时间。挂接时指明状态的 `type` 和 `instance`，两项控件分别使用不同实例。外部类型的提供者须在 GUI 包的 `requires` 中。首次读取尚未写入的实例时采用类型的 Schema 默认值。每个字段名都是非空字符串，直接指向对象的一个顶层字段。同一实例内两个控件用途不能指向同一个字段。写入保留其余字段。

- `monitor.aspect` 指向整数比例索引，-1 表示自动，0 至 4 见[具名视图](Views.md#nanoui-桌面)。`monitor.source` 指向来源字符串，可为编辑器的完整标识、播放器名、`#projection` 或空字符串。
- `transport.origin` 和 `transport.extent` 分别指向区间起点和正跨度，都是秒数。出厂控件的缩放档位只用于快捷选择，另一入口写入的 15.799 秒不会自动取整。
- `transport.position` 指向当前视图 `position` 中表示秒数的数值字段，缺省位置按 0 秒显示。仅在显式绑定时，控件才从这里读取和更新游标。投影格式声明的媒体求值参数仍由 [request](Observation.md) 决定。独立的 [surface](Surfaces.md) 在自己的节点上以 `cursor` 选择位置字段。

例如另一套 GUI 提供的 `lab.scope/window` 有 `offset` 和 `length` 两个数字字段，编辑器把自己的 `detail` 绑定到 `zoom` 实例。以下映射让外部时间尺和播放条使用这份取景，跳转写入 `position.elapsed`。另一位作者可以同时在位置中记录 `station`，跳转时会保留该字段。

```json
{"bindings":{"transport":{"type":"lab.scope/window","instance":"zoom","origin":"offset","extent":"length","position":"elapsed"}}}
```

### 对齐绘图区

`ruler` 的 `align` 可选 `monitor`（默认）或 `control`。前者在同窗监看编辑器上使用实际图像中的 [plot 横轴](Geometry.md)，未发布绘图区时用监看编辑图的整宽。原生波形与标尺共用波形的绘图区。独立尺、没有监看器或只有普通成片的窗口按标尺本身排版。显示刻度可取整，指针换算和共享位置保留原始数值。把监看器和外尺放在同一列，让两边绑定同一个区间。拾取图或与取景不同的数轴请使用独立尺或自绘。

## 组合规则

gui 的 ct_service 输入见 [服务](Frontends.md)。返回对象必须有 root，可有 route、chrome（默认 true）、spacebar（默认 false，true 让非文本输入时的空格切换播放）、openRoute 和 editRoute。route 为当前窗口的状态名，可以为空，最多 127 个 UTF-8 字节。打开或跟随到另一份合成时使用 openRoute，进入指定编辑目标时使用 editRoute。未指定时由插件根据下次输入决定。输出省略 route 时沿用输入，显式空串则回到空状态。名字无需注册，不写入作品。返回上级恢复原位置。按钮 to 切换 route，event 发出一次短字符串事件，服务下次计算可以据此返回新的布局和状态。插件不要在构造界面时写作品。切换路由没有作品修订。

每个节点有 kind，可指定 width、height（正数，单位为窗口点）。行和列默认填充剩余空间，多个未指定尺寸的内容区等分。按钮与文字默认按内容测量。容器的 children 是子节点数组。窗口在本地处理绘制、命中、重排、动画和键盘焦点。设备换算见 [桌面自动化](Automation.md)。

| kind | 参数与用途 |
| --- | --- |
| row、column | children，gap、padding 可选，chrome 为 true 时使用工具栏衬底 |
| label、spacer | label 的 text 为标题，spacer 占余量 |
| button | 必填 text 和窗口内唯一的 key，自动化目标即 key。可选 icon、selected、primary、badge（jobs 显示待处理数）。to、event 或 command 选择其一 |
| surface | 独立观察面，必须有 key、observer、viewId。画面目标为 image/键，监看控件已使用 image/stage。不同键各自挂接同一编辑空间，可同时显示 |
| outline、history | 作品列表、沿来源进入后的导航。history 没有上层时不占空间 |
| monitor | 当前视图的内容、视图选择和编辑器工具。可指定 fps 正数表示固定取样节奏。不指定则跟随播放时钟 |
| ruler | 当前视图的时间尺，可拖动定位，默认高 30 点。[align](#对齐绘图区) 选择横轴的来源 |
| transport | 当前视图的播放、归零、跟随、缩放和跳转控件，默认高 52 点。可选布尔字段 `range` 默认 true，设为 false 时隐藏取景缩放和范围文字，保留播放、跳转和当前时间 |
| properties | 当前目标的编辑控件。可选 layout 使用 [公共组件树](Interface.md)覆盖属性排布。默认调用 schema 服务 |
| sourceText | 当前目标的 CUT 文本编辑控件 |
| collection | 分组、素材、复制和环境另存工具 |
| jobList | 编辑空间中的后台作业列表与结果控制 |
| empty | 空目标的安装或创建控件 |

从 outline 到 empty 的工具在一棵树中各最多一次。任意多个观察面用 surface。容器可自由嵌套，深度最多 32 层，共最多 1024 个节点。错误会带上节点路径。窗口能否使用某项服务由包声明和实际安装共同决定。用到自动属性表时声明 schema，用到图像画布时声明 canvas。

监看、时间尺和播放条分别挂载。出厂 GUI 读取当前[编辑器的呈现声明](Editor.md#谁来画标尺)和合成包提示来决定布局。

- 播放条先看 `monitor.editorPresentation.transport`，再看 `monitor.presentation.transport`。两处均省略时，先检查格式是否声明了 number 或 integer 类型的 `request.fields.t`。有这个参数且能呈现 image、audio 或 av，或有这个参数且选中了编辑器或播放器，才默认提供播放条。静态画布可在合成包顶层写 `"presentation":{"transport":false}`。
- `monitor.editorPresentation.ruler` 为 `"self"` 时编辑器自己画尺，播放条仍提供取景缩放。`"none"` 时出厂 GUI 不挂外尺，并将播放条设为 `range:false`。`"external"` 显式要求外尺，即使没有播放条也能单独使用。省略标尺提示且有播放条时默认加外尺。切换编辑器不会改变共享实例。

其他 GUI 可按自己的规则选择控件。要把时间尺和播放条排在画面下方，可用 `{"kind":"column","children":[{"kind":"monitor"},{"kind":"ruler"},{"kind":"transport"}]}`。也可以只放画面，或将播放条移到窗口顶端。播放位置和取样节奏不随播放条的摆放位置改变。空格切换播放需在根输出设置 `spacebar:true`。

button 的 command 采用公共命令对象，例如 `{"op":"undo","args":{}}`。窗口填入当前 space。需要基于当前作品的操作可在参数中写入 `"$active"`、`"$revision"`，按下时确定合成和所见修订，换目标或重建界面后不把旧动作提交给新目标。桌面执行公共事务和校验，作者自己决定何时展示这些按钮。用独立的原生窗口或完全自定输入循环时，见 [frontend](Frontends.md)。

在正式桌面脚本的退出报告中，route 是当前局部状态，layoutIssue 给出组件树或属性布局的错误。属性布局错误同时包含提供者、目标包、错误代码和字段位置。传给 service.call 的单独请求只求值，完整的动态布局校验在实际挂载处完成。
