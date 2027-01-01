# 0.49 观察者与视图

**现场与取景**　一个观察者可以开多个视图，各视图内可为同一合成保留多份[现场](ViewFiles.md)。现场是一份可重新打开的编辑状态。用 view.store 复制角度，view.bind 决定从哪条引用进入时使用它。行业含义留在编辑器自己的 schema 或共享状态类型中。只在作品摄像机或参数本身改变时修改 CUT。按[绘图区](Geometry.md)发布本次实际画图的边界，交互沿用按下帧的映射。无需向宿主登记坐标轴或业务类别。

**0.49 视图文档**　[独立保存、文本编辑与进程恢复](ViewFiles.md)。临时视图可按需绑定文件。编辑器可拆成独立包，只在需要它的观察者处加载。

一条连接可以操作多个视图。同一个视图也可以同时显示在 GUI、MCP 或另一个入口。具名视图由空间维护，使用 `space`、`observer`、`viewId` 三项完整标识。后两项由创建方命名，均为非空字符串。窗口号、连接号和手势号均不构成视图身份。

例如助理要沿着作者正在看的轨道检查混音。应先查 `view.list` 并挂接已有视图。若要独立移动游标和选择，使用另一个 `viewId` 新建视图。

```python
# a、b 为接入同一运行时的两个 Client。s 是已打开的空间，i 是现有合成号。
key = dict(space=s, observer="alice", viewId="mix")
a.call("view.create", **key, id=i, position={"station": "A3"})
assert b.call("view.list", space=s)["views"]
v = b.call("view.attach", **key)
assert v["position"] == {"station": "A3"} and v["connections"] == 2
v = b.call("view.update", **key, generation=v["generation"], position={"station": "B1"})
assert a.call("view.attach", **key)["position"] == {"station": "B1"}
b.call("view.detach", **key)
a.call("view.close", **key)
```

## 字段和寿命

- `view.create` 创建并挂接，重名返回 `ViewExists`。省略目标时 `id=0`，非零目标必须在同一空间。未指定时 `position`、`states` 均为 `{}`，`focus` 为 `{"path":"","keys":[]}`。
- `view.list` 返回 `{"views":[...]}`。必填 `space`，可再按 `observer`、`viewId` 筛选。其余五项操作均填完整标识并直接返回视图记录。每条记录包含三项标识与 `id,position,focus,states,generation,attached,connections,ready,busy`。`attached` 表示本连接是否挂接，`connections` 是当前挂接数。
- `view.attach` 可重复调用以读取最新状态，同一连接只计一次。显式挂接后沿用同一组三项标识调用 [view、state、observe、pointer](Gestures.md) 和 [nav.*](Location.md)。已选编辑器及其设置可由 `state.view` 读取。未登记的临时视图只属于当前连接。
- `view.update` 可传 `id`、`position`、`focus`、`states`。位置和焦点分别整体替换。状态按实例名合并，每个实例的值整体替换。直接改目标会先取回该目标的默认现场，首次进入时使用空状态，再应用显式字段。直接选择不沿用旧引用路径。校验失败时整笔放弃。提交时可带上次读到的 `generation`，若共享字段已变化则返回 `StaleView`。先重新读取，再决定如何修改。该版本与手势、编辑器私有设置、挂接数和作品修订相互独立。
- `view.detach` 或连接断开时，释放该入口在此视图上的未提交手势。其他入口不能接管进行中的笔画。所有入口离开后，具名视图仍可再次挂接。要彻底销毁，先挂接并调用 `view.close`。尚有其他连接时返回 `ViewInUse`。关闭编辑空间则释放其中全部视图。

视图操作不产生作品修订、不写入 CUT、不改变投影。可复看的 `frame` 是图像凭据，不能用来接管其他入口的笔画。在自己的入口重新观察并获取 `observation` 后再按下。每笔 `down、drag、up` 或取消使用发起该笔的连接。窗口的输入法、悬停、焦点仍由当地 GUI 管理。

## 观察和接手

挂接后用 `state` 读已确认的编辑器设置，用 `observe` 读图。`view` 会选择编辑器，即使省略 `settings` 也可能改变当前选择。两条连接可以同时调用 `observe`，各自保留自己的图幅和命中编号。观察不会占用写入位置，开始手势、导航或更换目标时无须等慢图画完。取图期间所用输入已改变，过时的图可能返回 `StaleInput`，应按最新状态重新观察。

视图记录的 `ready` 表示此刻没有正在处理的视图写入或未结束的手势。它不保证桌面已经呈现某张图，也不为调用者预留下一次写入。要确定桌面画面，请核对 [frame.watch](Frames.md) 登记的合成、请求和修订。

| `busy` | `ready` | 另一连接可以做什么 |
| --- | --- | --- |
| 空串 | true | 重新观察，确认身份后按下 |
| `writing` | false | 仍可读图。另一连接正在处理手势或导航，冲突写入可能收到 `ViewBusy` |
| `gesture` | false | 原连接仍在拖动。其他连接可看草稿，无法接管笔画，换目标会收到 `GestureInProgress` |

处理手势事件时优先报告 `writing`。此时其他连接取得的编辑图只供查看，`pointer=false`、`observation=0`。已按下后，其他连接在同一个视图中观察该编辑器会看到草稿。普通投影仍取已提交内容，显式传 `preview=True` 才取草稿。原连接可按原编号继续操作，无须等待自己松手。

```python
# b 已挂接 key。等候期间仅查询状态，不重发任何写操作。
v = b.wait_view_ready(**key, timeout=2)
if v["id"] == i:
    image = b.call("observe", **key, id=i, editor="demo.dial/main",
                   request={"width": 240, "height": 64},
                   delivery={"encoding": "none"})
```

[Client.wait_view_ready](../client.py) 轮询 `view.list`，`timeout` 以秒计，默认 5 秒，传 0 只查一次。仍忙时抛出 `TimeoutError`，视图已关闭时抛出 `LookupError`。超时只限制轮询，无法中止已发出的通信。接手前复核目标和 `generation`，按下前检查当前回复的 `pointer`、`preview` 和 `observation`。写入没有收到回复时先核对实际状态，避免重复提交。

## 位置、状态类型与实例

`position` 表达当前位置。引用者和来源插件约定具体字段，宿主只保存与传递对象。例如轨道编辑器用 `{"t":36}` 表达本层 36 秒，站点图用 `{"station":"A3"}` 表达车站。只想临时观察其他位置，直接传 [观察请求](Observation.md)，无需改变视图。无位置需求时省略即可。

公共插件可以在清单顶层声明 `viewTypes`，无需提供合成。类型的 Schema 必须是可以生成默认值的对象，不引用合成、素材或作品内的行。实例名和类型键沿用包名规则。以下示例假设包名为 `demo.map`。

```json
{
  "viewTypes": {
    "range": {
      "type": "object",
      "fields": {
        "first": {"type": "number", "default": 0},
        "span": {"type": "number", "min": 0.01, "default": 50}
      }
    }
  }
}
```

安装提供类型的包后，可以在一个具名视图中创建两份相同类型的状态。

```python
def extent(first, span):
    return {"type": "demo.map/range", "value": {"first": first, "span": span}}

v = a.call("view.create", **key, id=i, states={
    "detail": extent(3, 20), "overview": extent(0, 200)
})
v = a.call("view.update", **key, generation=v["generation"],
           states={"detail": extent(4, 12.75)})
assert v["states"]["overview"]["value"]["span"] == 200
```

同一视图同一导航层里的 `detail` 是一份实例。两个编辑器经[绑定](Editor.md)使用它，任何一方提交修改后另一方都能读到新值。另一实例 `overview` 同样使用 `demo.map/range`，范围依然独立。另一个视图、另一个导航层也可使用相同的名字。它们不会互相改动。

`states` 中每项都要指定 `type` 和 `value`。同一实例的类型保持不变。值中没有提供的字段按 Schema 取默认值，若想保留已有字段，请先在上次读到的值上做修改，再携带对应 `generation` 提交。使用 `plugins` 加 `space` 可读取当前空间实际提供的类型。业务合成不因观察者使用哪种状态而增加包依赖。

## NanoUI 桌面

新窗口默认创建从 `stage-1` 起递增的观察者，使用 `viewId="stage"`，若名称已占用则继续递增。先查 `view.list` 确定实际名称。顶部视图菜单可挂接同空间的其他具名视图。切换时只释放本地入口及其未提交手势。

出厂界面用 `states.desktop` 保存 `ct.gui/desk` 的 `source` 和 `aspect`。来源可为编辑器完整标识、播放器名、`#projection` 或空字符串。宽高比用 -1 代表自动，0 自由，1 横屏 16∶9，2 竖屏 9∶16，3 正方形，4 横屏 4∶3。

自动取景优先采用合成包顶层的 `presentation.aspect`，值为正数，表示宽除以高。未给出建议比例时，带数值型 `t` 的画面按投影格式 `request.fields.width.default` 与 `height.default` 的比例完整显示，音画也优先取这两个默认尺寸。比如默认 640 × 360 的视频在窄窗口会居中留边。格式的默认尺寸不能说明每份素材的实际宽高，竖屏素材可手动选择 9∶16。没有这些提示的静态图沿用自由取景。编辑器自行决定怎样布置画面。切换比例只改变当前现场，不会写入作品。

有时间范围需求时，出厂界面用 `states.timeline` 保存 `ct.timeline/range`。其中 `first` 是起点，`span` 是跨度，单位为秒。控件可提供缩放档位，接手其他入口的任意有效跨度时应保留其精度。其他界面可以有自己的状态组合。

## 选择与引用链

具名视图沿引用进入时，目标、局部位置和命中的成员选择随导航一起更新。上层视图保留它自己的取景和选择。正常返回恢复原位，要求同步返回时才沿原路径反推位置。把同一视图从一个入口卸下再挂回，仍可沿原链返回。主动改成无关目标才放弃这条链。每次操作后用 `nav.state` 看引用层次，用 `view.attach` 读共享状态。

自绘编辑器通过 [focus](Editor.md#同一视图里的选择) 声明它选择的主对象。选中的行通过数组路径和稳定键识别。例如同一视图的发音卷帘选中一个音符，检查器可以从 `focus={"path":"/notes","keys":["n5"]}` 找到它。没有声明的字段，以及其他数组里的同名键都不能推断为同一选择。手势草稿中的临时选择不能改变另一个视图。对作品做批量改写仍须携带修订和明确对象，不能把播放头所在位置当成用户的授权范围。

主选择变更后应重新读 `generation`。删除已选行或其父行时，原来位置上的下一行不会自动补选。若多选中有一项失效，整组取消选择，避免误改剩下几行。合成引用的成员、视图的选择和动作的输入属于三个不同用途。只有动作的明确参数决定作品中哪几行会被改写。
