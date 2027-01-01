# 0.49 · 同窗观察多个视图

[工作区](Workspace.md) 的 `surface` 在当前编辑空间挂接一个[具名视图](Views.md)。GUI 包声明 `"uses":["canvas"]`。例如同时检查同一份合成的两个时刻，返回如下组件树。

```json
{"root":{"kind":"row","children":[
  {"kind":"surface","key":"before","observer":"pair","viewId":"left","cursor":"t","position":{"t":0}},
  {"kind":"surface","key":"after","observer":"pair","viewId":"right","cursor":"t","position":{"t":1.5}}
]}}
```

三个非空字符串必填。窗口内唯一的 `key` 标识控件，重排时保持不变，自动化目标为 `image/<key>`。空间、`observer` 和 `viewId` 一起标识视图。需要独立的游标、选择和取景时使用不同的视图。

首次创建视图时，`id` 默认取当前合成号，可选对象 `position` 设定初始位置，省略则为空对象。位置字段由插件约定，时间类插件可用 `{"t":1.5}` 表示第 1.5 秒。可选的 `cursor` 指定从位置的哪个顶层数值字段读取媒体时刻，单位为秒。例如 `"cursor":"elapsed"` 对应 `{"elapsed":1.5}`。未绑定时不从位置读取时刻，编辑器仍能看到完整的位置对象。未指定 `id` 且尚未选中合成时，控件等待第一次选择。指定了不存在的合成号时，只在这个控件内提示缺失，其他画面仍可使用。

已有视图沿用其目标和位置。窗口改变大小、面板重新出现或插件重新求布局都不会重置它。切换目标或移动游标通过 `view.update` 完成。若目标为空，先从同一空间选定有效合成。

省略 `editor` 和 `player` 时显示图像投影。可指定编辑器完整标识 `editor` 来直接拖动编辑，或指定 `player` 解释投影，两者互斥。可用正数 `aspect` 指定宽高比。画面使用进程内图像，不需要安装 PNG 编码器。观察面不单独启动音频输出。

例如 MCP 连接已接入同一空间，左侧继续看原来的画面，右侧改看合成 `i` 的第 3 秒。

```python
key = dict(space=s, observer="pair", viewId="right")
v = client.call("view.attach", **key)
client.call("view.update", **key, generation=v["generation"], id=i, position={"t":3})
client.call("view.detach", **key)
```

界面更新后，移动和点击以各自画面为准。移除控件或更换目标会取消该控件未完成的手势，释放本地取图任务和挂接。视图留在编辑空间，其他连接仍可使用。只改视图不修改作品，也不推进修订。

两个控件可以挂接同一视图，各自按自己的画幅取图。仅重绘不会阻止另一入口接手。一个入口按下后，另一个入口可看同一编辑器的草稿，不能代它松手。需要接手时按[视图就绪状态](Views.md#观察和接手)等待，再按自己的图操作。

若编辑器提供[图内目标](Automation.md#编辑器提供的图内目标)，先在当前画面的 `targets` 中按稳定键和动作找到命中区域，再按 `image/<key>` 的实际像素矩形换算到窗口。这里的控件键和图内对象键各有自己的作用域。更换目标、重排或缩放后要重查矩形与画面。两个控件共用同一视图时，在 [frame.list](Frames.md) 里用 `surface` 区分各自登记的画面，它的值就是 `image/<key>`。
