# 0.46 的编辑图和指针手势

以 [刻度盘](../example/demo.dial/plugin.zig) 为例。左右两个窗口都在编辑同一个刻度盘，左边隐藏中线、右边显示中线。左边按下拖动时，只有左边能读到草稿。松开后两边的刻度位置一起改变，是否显示中线仍各自独立。

宿主按空间 `space`、观察者 `observer`、视图 `viewId`、合成 `id` 和完整编辑器名 `editor` 维护设置。临时视图由连接独立维护。要跨入口共享编辑器设置，使用[具名视图](Views.md)并显式挂接。`observer` 和 `viewId` 都是字符串，省略时取空串。两个窗口要分别使用不同的观察者或视图编号。同一笔的所有调用须来自同一连接，并使用相同的空间、观察者和视图。

## 通过 MCP 操作

`frame` 是可复看的图像编号，`observation` 绑定当前编辑手势。前者可以跨连接复看，后者受同一连接、视图和手势生存期约束。原尺寸整图可以直接按下面示例操作。若用了交付裁切或缩放，先用 [frame.point](Frames.md) 换回编辑图的原始像素，再调用 `pointer`。

假定已用 [Client](../client.py) 打开连接 `c`，安装 `demo.scale`、`demo.dial` 并打开空间 `s`。

```python
i = c.call("create", space=s, plugin="demo.dial")["id"]
left = dict(space=s, observer="alice", viewId="left")
right = dict(space=s, observer="alice", viewId="right")
editor = "demo.dial/main"
c.call("view", **left, id=i, editor=editor, settings={"guides": False})
c.call("view", **right, id=i, editor=editor)
assert c.call("state", **right)["view"]["settings"]["guides"]

frame = c.call("observe", **left, id=i, editor=editor,
               request={"width": 200, "height": 40})
assert frame["pointer"] and not frame["preview"]
stroke = dict(left, observation=frame["observation"])
c.call("pointer", **stroke, phase="down", x=50, y=12)
c.call("pointer", **stroke, phase="drag", x=135, y=12, pressure=0.7)
assert c.call("observe", **left, id=i, preview=True)["value"]["fraction"] == 0.675
assert c.call("observe", **right, id=i)["value"]["fraction"] == 0.25

c.call("pointer", **stroke, phase="up", x=205, y=12)
assert c.call("observe", **right, id=i)["value"]["fraction"] == 0.675
c.call("undo", space=s)
assert c.call("observe", **left, id=i)["value"]["fraction"] == 0.25
```

图宽 200 像素，最后一个有效横坐标是 135，所以位置是 135 / 200 = 0.675。松手时横坐标 205 已经越界，宿主沿用上次有效的坐标和笔压。要放弃这次操作，在 `up` 之前改发 `c.call("pointer", **stroke, phase="cancel")`。

| 调用 | 字段和返回值 |
|---|---|
| `editors` | 传 `space`、`id`，返回可用的完整编辑器名数组 `editors`。标记 `primary:true` 的排在前面，同级按完整名称排序。 |
| `view` | 传 `space`、`id`，可加 `observer`、`viewId`、`editor`、`settings`。第一次选择合成时默认取首个可用编辑器，传空字符串退出编辑器。省略 `settings` 时恢复已有设置，声明 [focus](Editor.md#同一视图里的选择) 的主选择跟随具名视图。显式传设置对象时按 Schema 补默认值并校验。返回 `id`、`editor`、`settings`、`editors`。 |
| `state` | 传 `space`，可加 `observer`、`viewId`。返回的 `view` 给出当前选中的 `id`、`editor` 和已确认的 `settings`。没有选择时为空对象。 |
| `observe` | 传 `space`、`id`，可加 `observer`、`viewId`、`request`、`revision`、`editor`、`player`、`preview`、`delivery` 和编辑图专用的 `appearance`。显式传非空 `editor` 才取编辑图，不能同时指定非空播放器名。编辑图带有 `view`、`pointer`、`preview` 和 `observation`。编辑器只读时 `pointer` 为假且编号为 0。 |
| `pointer` | 传 `space`、`observation`、`phase` 和原来的 `observer`、`viewId`。除 `cancel` 外还要传 `x`、`y`，可加 `pressure`。按下和拖动返回 `preview:true`、`id`、`revision` 和 `observation`。只有本次传 `includeValues:true` 才另回完整临时 `values`。松开返回 `id` 和 `revision`，采纳新素材时另有 `createdAssets`。取消返回 `cancelled:true`。 |

手势内每一步都保留草稿，返回内容由当次调用选择。只在需要核对逻辑的那一步取 `values`。例如 `c.call("pointer", **stroke, phase="drag", x=135, y=12, includeValues=True)["values"]`。取画面直接再次观察，查看已提交的一个字段用 `read(path=...)`。已知键而且只想选中对象时，使用[具名视图的主选择](Editor.md#同一视图里的选择)，无需制造一笔手势。

直接传 `editor` 取图也能开始交互。按下前使用这个编辑器最近一次成功取图返回的正整数 `observation`。切换目标、编辑器或设置后要重新取图。拖动中再取同一编辑图会显示临时结果，沿用原编号、原始事件画幅和采样条件。结束后旧编号失效。

选中本合成内的对象用 `local`，选择上游投影公开的成员用 `member`。两者都在编辑器的设置 Schema 中声明。已选的对象被删除后，宿主清空失效的选择，保留缩放等其他设置。比如将刻度表 A 切换为刻度表 B，即使两张表里都有键 `b`，A 中选中的 `b` 也不会自动变成 B 中的 `b`。

普通 `observe` 和独立播放器默认读已提交的投影。显式传 `preview:true` 可查看当前视图、当前合成的手势草稿投影。没有手势时返回已提交投影和 `preview:false`。同一视图有多笔草稿时优先看选中的编辑器，无法区分时返回 `AmbiguousPreview`。其他合成引用该合成时始终得到已提交的投影。

## 编辑器如何处理一次手势

在 [界面声明](Interface.md) 中指定 `pointer:true`。带有 `ct_draw` 的编辑器可以只显示图像。单独分发的编辑器需将目标包列入 `requires`，`target` 指向目标包名。完整标识使用提供编辑器的包名和键，例如 `desk.dial/strip`。编辑器包不因此进入作品依赖。

- `ct_draw(c, values, view)` 接收逻辑和视图。若要在编辑图中叠加目标投影，可调用 `c->preview(c)`。声明为 `image` 时提交与请求宽高一致的 RGBA8 字节。
- `ct_interact(c, values, view, event, gesture)` 的输入只读。`event.phase` 依次为 `down`、零次或多次 `drag`、`up`。`x` 和 `y` 是以图片左上角为原点的像素坐标，可有小数。有效范围为 `[0,width)`、`[0,height)`。时间型请求的 `t` 以秒为单位，`pressure` 的范围为 0 至 1，默认 1。画外按下被拒绝，画外拖动保留上次有效点。
- 若按下所用画面发布了[绘图区](Geometry.md)，同一笔的每个事件都带有原图像素中的 `event.plot`。即使拖动预览画出了不同的范围，这一笔仍按起初的范围计算。未发布时省略。这个字段只由运行时提供，指针调用者不能指定或替换。
- 回复对象可含完整的 `values`，或 `action` 对象中的 `name`、`args`。这两种写法互斥。动作由目标包同步执行。还可返回 `view` 和 `gesture`。省略任一项就沿用上次结果，空回复对象表示没有变化。
- `gesture` 初始为空对象，只能放 JSON 值。按下时可记住对象的稳定键 `$id` 和起点。后续回调拿到上一事件的草稿、视图和这次手势的记忆。即使另外一个窗口调整了行顺序，松手时也能按键把值写给按下时的对象。
- 宿主自动记录画面和手势各自读过的字段、顺序和上游来源。按下时核对画面，松手时核对交互依赖。若任一步因输入变化而拒绝，请重新取图再操作。提交走与完整逻辑写入相同的合并和校验。
- 只有松手成功才确认新视图、逻辑和暂存的素材。仅改视图、逻辑未变且没有新素材时都不会新增作品修订。取消、断开、关闭、提交冲突会丢弃整笔草稿，插件不会收到 `cancel`。视图和手势也不会写入作品。

### 同一张画面的不同坐标

用 MCP 时向 `pointer` 传观察编号及这次观察图内的坐标。用 GUI 时按[画面标识](Automation.md#定位画布)读取窗口中的实际画面矩形和设备倍率，按下的位置以已显示的画面为准。两个入口都把位置换算到对应编辑图，插件只处理图内坐标。不要把窗口设备倍率再次乘到 `event.x` 或 `event.y` 上。

### 长时间暂停的手势

正在拖动时如果其他编辑者提交了很多次，最初按下时的版本可能已离开历史记录。0.46 保留 64 步撤销记录。若发生 `StaleRevision`，重新读取最新修订、确认原对象仍存在并重新观察，避免把旧位置直接套在新画面上。基线不可用与同一字段发生写入冲突是两种情况。
