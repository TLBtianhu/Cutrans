# 0.49 观察需求

位置、请求和交付是三件事。当前视图的 position 可以是站点编号、坐标或空对象。由调用方把需要的部分转换成目标格式声明的 request。一次 observe 不移动视图，也不把整份视图送入投影。跨格式读取只传给接收者理解的参数。静态格式可以完全没有 t。举例来说，时间型格式可在格式条目中写下

```json
{"request":{"type":"object","fields":{"t":{"type":"number","default":0,"unit":"s"}}}}
```

## 进入投影的参数

`ct_render`、`ct_action` 和投影缓存只使用格式声明的参数。未声明 `request` 时，求值请求是 `{}`。例如上面的时间型数据格式只需要 `t`。同一时刻画成 320 × 180 和 640 × 360 两张图，播放器需要重新绘制，原数据可以复用。换了 `t` 就要重新判断。

画幅或音频块会影响投影时，格式所有者把对应的整数和默认值直接写进 `request.fields`。例如下面的静态图像格式没有时间。

```json
{"present":"image","request":{"type":"object","fields":{
  "width":{"type":"integer","min":1,"default":640},
  "height":{"type":"integer","min":1,"default":360}
}}}
```

|入口|收到的参数|
|---|---|
|原生 image、audio、av|格式分别必须声明宽高、采样率与块长、全部四项。自定义格式只声明计算实际需要的字段。|
|播放器和编辑器|先沿用投影参数，再按输出 `as` 补足图像的 width、height 或声音的 rate、frames。av 需要两组。补入项优先用调用方的值，省略时分别取 640、360 像素、48,000 Hz、2,048 帧。|
|编辑器的 preview|只给投影参数。仅绘制需要的尺寸、倍率和位置不会传给投影。|
|读取上游|每次按接收格式筛选和补齐，即使直接转发当前请求。自定义字段同名而含义不同时，引用者应先换算或移除。|

指定 `editor` 且该编辑器声明 `presentation.monitor:true` 时，`observe` 可单独请求 `{"signal":"audio"}`，只返回 [audio](Monitoring.md)。此时编辑器收到采样参数和 `signal:"audio"`，位置为空对象。目标格式没有声明 `signal` 时，`preview` 的投影请求中也没有它。若目标本身按 [AV 请求](Projection.md#按需读取音画)提供单路声音，投影仍保留 `audio` 外层。

外层可以给出本次用不到的四种布局参数，宿主会丢弃无关项。其他未声明的采样字段返回 `UnknownRequestField`。例如给上面的静态图传 `rate` 不会让它重算，传 `t` 会报错。数值限制见 [Spec](Spec.md)。观察结果的 `request` 记录实际入口收到的请求。用 [stats](Runtime.md#核对一次观察实际取了什么) 查看本次每层投影收到的参数。引用进入和返回仍用[定位](Location.md)的独立请求。

## 等待与交付

每次观察有三个独立的问题。谁在什么视图等，想要哪个合成在什么条件下的结果，结果送往哪里。GUI、MCP 和播放器都可以消费同一份已经核对过输入的结果。等待者、任务、像素存储、帧号和编辑手势各有独立寿命。

|使用场景|等待规则|
|---|---|
|逐次取样、校验、导出|默认 exact。后续拖动不会取消这次请求。|
|拖动游标、改变画幅、追踪最新状态|latest。替换同一视图尚在等待的需求，旧任务完成后也不能覆盖新画面。|
|连续播放|播放器掌握时钟。按实际显示时刻取帧，预测可以跳过。见[预取](Prefetch.md)。|

通过连接到同一桌面的两条 MCP 连接，分别提交以下调用。第一条仍在等待时，第二条可替换它。

```python
def look(c, t):
    return c.call("observe", space=s, id=n, observer="desk-a", viewId="left",
                  demand="latest", request=dict(t=t, width=640, height=360),
                  delivery=dict(encoding="none"))
```

latest 要求显式非空 observer 和 viewId。空间、观察者、视图和显示位置共同标识替换序列。桌面附加连接和无窗口服务都遵循同一个约定。省略 demandTarget 时按 id、editor、player、preview 和 job 区分位置。显式 demandTarget 是 1 到 128 个 UTF-8 字节的名字，只用于 latest。两个同源位置用不同名字，同一个位置切换合成时沿用同名。显式位置与默认位置独立。时间、缩放、编码和客户端连接都不决定替换关系。独立操作者请用不同名称。被替换的等待返回 Superseded。计算经校验进入交付后，已有的交付可完成。一次同步连接会依次处理命令，无法抢先送入下一条。手势仍按发起连接隔离。主动挂接[具名视图](Views.md)可共享编辑状态。编辑、保存、指针事件和精确观察不进入替换序列。

`request` 只写投影运算条件。切换交付编码、裁切或复看同帧用 [delivery 和 frame.get](Frames.md)。GPU 终端见 [Metal](Metal.md)。只要还有等待者需要结果，取消一个视图就不应终止共享计算。调度细节和插件收尾义务见[等待与取消](Scheduling.md)。任何可复用的值仍须通过实际读取的输入校验。
