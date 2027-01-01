# 给独立作者的 Zig 插件开发说明 · Cutrans 0.49.0 · 构建 116

音频插件按请求的内容范围求值。设备一次需要多少帧由运行端处理，插件无需假定一个固定回调长度。短试听的计量和取消见[监听与播放](docs/Monitoring.md#设备和流)。

## 先确定需要固定依赖还是让作者选择

固定库用 [ct.Function](docs/Calls.md) 声明一次函数原型，由 SDK 补入正确的 CT。需要让不同作者各自提供算法时，先看[按动作选择实现](docs/Capabilities.md)。独立开发发声插件只需实现[语音约定](docs/Speech.md)，用 SDK 内的 deps/ct.speech 作为直接依赖。没有模型或参考录音也能实现。生成和采纳分开，记录实际选中的包和参数。

调试准备与交付时先看[试听状态](docs/Monitoring.md)，定长试听用 lengthFrames。查[资源](docs/Metering.md)时默认只读摘要，明细传 instances="all" 或分页条件。只在需要对照时展开完整结果。

请使用 ABI 49。ABI 约定应用与插件交换的类型、参数次序和回调签名。清单写 `"abi":49`。基本流程只需要完整 SDK、Zig 0.17.1 和 Python 3.9 以上版本。正式联调时再使用同一构建的应用和运行组件。

实现参数对象可以声明 `title`，窄窗口使用短标题。试听输入时长后可按回车直接开始，或点击试听按钮。两种操作只需选一种。停止播放会将这一路取消传给尚未交付首块的计算。插件应在长循环中检查取消，并释放未完成的资源。详见[定长试听](docs/Monitoring.md#定长试听)。

## 共享构造时的取消

当两次请求需要同一个实例，首个请求可能已经在构造它。若构造中调用 `c.cancelled()` 得知本次请求已取消，释放未完成的部分并返回空。另一个仍有需求的调用会带着自己的参数重新申请。成功发布的实例可直接复用。预算拒绝和正常构造失败分别返回，不自动重试。详见[运行实例](docs/Instances.md)。

`ct.Pool(T, Args)` 在同步构造时可以传字符串指针、结构体或 void。Args 只借用到构造返回，长期保留的数据应复制到实例的内存中。

## 先分清当前调用者和当前任务

每个包只写直接用到的 `requires`。语音库调用推理库，朗读插件只调用语音库，朗读包无须知道推理库。动态调用用 `const api = c.bind("demo.voice", "say") orelse return c.fail("voice unavailable");`，再用 `api.invoke(Say, .{text})`，其中 Say 是首参为 `*ct.CT` 的函数指针类型。声明 `link` 的库用 `c.linked("demo.voice")` 取得对应的 Call，再传给 extern 函数。纯数值函数不需要 Call。见[调用身份与替换](docs/Calls.md)和[离线三层示例](docs/Mock.md#按调用包验证依赖)。桌面与 MCP 按步骤交接可使用 [automation.Pause](docs/Automation.md)，不依赖固定长短的等待。

在库内按当前身份借实例。需要分辨失败时传 `.status = &status`，变量类型为 `ct.InstanceStatus`。只有可选的加速资源才能在预算不足时切回等价计算。实例持有的外部池可用 `m.reportPool(m, active, idle, reclaimable, idleDelayMs)` 报告字节数和空闲回收时间，详见[计量](docs/Metering.md)。

库自己提供实例的析构与收缩回调。构造耗时较长时检查 `c.cancelled()`，收到取消后释放半成品并返回空。宿主让另一位仍有需求的读者接手，已在等候的同一批读者共享结果或错误。按[运行实例](docs/Instances.md)区分取消、失败和正在析构时的暂不可用。不要在插件内为每位读者反复启动构造。

准备入口用 [runtime.prepare](docs/Preparation.md)，显式传 `request` 才取样。改作品前可用 [transaction](docs/Transactions.md) 传 `preview:true`、已有目标的 `target` 和 `includeBefore:true` 核对同一请求的两份内容。候选重名时按稳定键选择，定位错误时看对应合成和字段路径。

## 准备开发

池构造时没有参数，可以用 `ct.Pool(T, void)` 和 `.borrow(c, spec, {})`。高频小对象适合由插件从整页划分，宿主只需为所借整页记账。对于操作系统提供的不可变数据，先确认系统是否能按需共享页面。若能共享，保留系统对象并对唯一的底层存储使用一次已知长度票据。不要为了计量再复制整段素材。

先在自己的工作区复制一个[可运行示例](#先选一个能运行的例子)。在包内写 `plugin.json` 和 `plugin.zig`。从 SDK 根目录运行 [pack.py](pack.py)，它会把 [api/Cutrans.zig](api/Cutrans.zig) 注册成 `@import("cutrans")`，并按目标翻译 [C 回调表](api/Cutrans.h)。跨平台纯函数库直接用 Zig 的 `export fn` 导出，详见[公共计算库](docs/Portable.md)。平台桥接的编译条件见[平台约定](docs/Platforms.md)。

作者只需引用 [docs/](docs/) 下的[公开接口](docs/Contract.md)、[清单规范](docs/Spec.md)和所用依赖。发行 SDK 的 `deps/<包名>/` 按 [dependencies.json](dependencies.json) 提供打包和模拟所需的快照，例如 `--lib deps/ct.layers`。为已有合成单独写编辑器时，请使用目标包公开的 Schema 和动作。交付给用户的文件是 CTI 和必要附件。

## 从一份输入做局部处理

已经有一份分层图，想只改一层，其他内容继续随原画变化。把输入声明为必填的同格式顶层 ref，在包清单中写下面这段。例中省略了包身份、依赖和调整参数。

```json
{
  "projection": "ct.layers",
  "publish": {"layers": {"source": "/source"}},
  "schema": {"type":"object","fields":{
    "source":{"type":"ref","format":"ct.layers","required":true},
    "layer":{"type":"member","source":"/source","collection":"layers"}
  }}
}
```

- 只有本层真正创建成员时才用 `publish.layers.path` 指向本地对象数组。沿用时保留整个公开目录及原顺序，在 `ct_render` 里计算本层自己的内容。实际取样仍发给直接来源，按请求选择键、区域或时窗。来自同一目录的两个结果可以有不同的像素和采样。见[投影](docs/Projection.md)、[分层图](docs/Layers.md)和[分轨](docs/Audio.md)。
- 同键换源要检查[每一跳](docs/Origins.md)。定位到公开成员时，本层可能没有可聚焦的本地行。按实际引用继续[进入来源](docs/Location.md)。共享成员、渲染和位置变换分别验证。
- 用 [capabilities 和 impact](docs/Impact.md) 找可以插入的处理工具和潜在影响，试改后按请求比较。用 [transaction](docs/Transactions.md) 预演创建、调整和改指，再把整笔变化提交一次。GUI、MCP 和文本操作共享对象键和校验。运行时持有环境期间请经事务接口写入。
- 只想交付文件的后台动作声明 `output:true`。调用方给 `job.start` 指定新的目录 `output`，插件用 `c.exporting()` 选择分块输出路径，检查每次写入、取消和重置的结果。任务以 `exported` 结束，无须提交或修改作品。确实需要把结果存成环境素材时才走生成与采纳流程。见[输出约定](docs/Output.md)。
- 共用设备库的空闲池由真正的分配器提供者控制。使用者只归还自己借用的资源。依赖方只有已编译包时，打包可传 `--lib /path/to/ct.mlx.cti`，运行时安装含 `package.json` 和附件的完整依赖包目录。模拟器需要源目录，只有二进制时直接用同批运行时测试。验证一个使用者退出时，另一位能否保持正确输出和复用。见[共享实例](docs/Instances.md)。

## 运行实例与观察约定

- 需要主动收缩的池在类型上实现可选的 `pub fn shrink(self: *T, memory: *ct.Memory) void`。释放可重建的内容，保持对象可用。用 `runtime.trim` 的 `level="warning"` 实测，核对同一实例能再次借用。无参调用会销毁闲置对象。[示例与限制](docs/Instances.md#内存压力与闲置收缩)
- 重复观察用 `demand="latest"`，同源的主图和放大图分别传 `demandTarget="main"`、`demandTarget="detail"`。这些名称只标识等待位置。桌面和无窗口服务遵守[同一规则](docs/Observation.md)。
- 试听时用 `playback.start` 的 `waitReady=false` 立即返回。按返回的会话名查询或停止，检查 [phase](docs/Monitoring.md)。不要以命令接收时间推算声音已播放。
- 确定性要求归计算实现。对要求逐位一致的输出，固定所需的地址对齐、运算顺序和种子，复测冷算、重用、收缩和重建。浮点误差允许范围需写明单位、比较方法和适用的平台。

## 开发时怎样分配内存

普通 Zig 内核使用标准分配器。一次计算把 `c.allocator()` 传给算法，跨请求复用的实例改用构造函数收到的 `memory.allocator()`。两者可以在各自寿命内传给工作线程。异步计算必须在 join 前结束访问，实例的所有线程须在析构返回前结束。调用表和实例借用本身不能交给后台。发布音画仍走 `c.buffer()` 或交付协议，不能把临时地址写入投影。

见[资源提供插件和实例示例](docs/Instances.md)。常规分配不填预算。只有外部库自行持有存储时，才由库适配层使用 `memory.account(bytes, .known)` 或 `.estimate`，未知用 `memory.account(0, .unknown)`。失败要处理，成功的票据在底层真正归还时 release。已经从上游分配器取得的存储切勿再报。做自己的资源池时可只写公共库，不需要合成和专用界面。向调用者公开普通函数，传入分配器或池句柄，固定实现走 requires 和 link。提供不同池实现也可共用上层库的约定。作品只保存影响创作结果的选择。

实测时先用 `runtime.resources` 看创建、借用和字节变化。进入 `tab/tasks` 和 `runtime/resources` 后，从 `runtime/counters` 读取累计事件。用 `runtime/shrink` 收缩可重建数据，用 `runtime/trim` 完整清理闲置实例。创建或复用后仍可能取消，计数分别核对。独立模拟时用 `--warmup '{}' --shrink` 原样预热。想在另一个位置预热，用 `--warmup` 传该格式自己的请求字段对象。投影命中可能直接绕过插件。需要检查实例复用时传 `stats:true` 并确认 samples 中实际计算了目标，再看申请增量。验证构造失败前先清理闲置，确认实际调用了构造函数。

如果独立的读取器还要使用同一分配，在原始分配有效时用 `memory.hold(ptr)` 多持有一次。按原计划归还原始内存，使用者最终 `storage.drop()`。归还后只可访问被持有的数据，不能继续使用原来的分配器。详见[交接与归还](docs/Instances.md#交接与归还)。

## 什么时候初始化

先让一个请求在空状态下算对。工作只执行一次时用局部变量，独享的连续解码进度留给 state。多次测量确实重复打开了同一索引或管线，再按[运行实例](docs/Instances.md)用 `c.acquire` 借用、`defer lease.release()` 归还。只读对象用 shared，逐次独占且能重置的工作对象用 exclusive。首次构造、复用、主动回收后重建必须得到相同结果。用 `runtime.resources` 检查持有者和成本，`runtime.trim` 释放空闲实例。用 `c.assetDigest(id)` 识别素材，或以 `c.fileDigest(package, path)` 加选择名和包内路径识别附件。申请未成功时先查 `c.cancelled()`，以免取消后又执行昂贵的备用计算。命中投影缓存可能完全跳过插件入口，测试复用需要改变采样请求，同时保持资源键不变。

插件的依赖定义可以向谁申请，调用点决定何时实际需要。不要在安装时启动所有模型，也不要把一次借用写入合成、编辑状态或异步作业。需要跨包复用时，由提供包约定对象布局、创建和销毁方法，消费者引用同一个公开约定。新版本仅支持 ABI 49。

## 从哪个视图开始

先分清[试听与作品输出](docs/Monitoring.md)。临时独听、隐藏等编辑设置由当前视图维护。需要连续试听时，编辑器声明 monitor，并为同一份状态提供只取声音的路径。

| 目的 | 调用和核对方法 |
| --- | --- |
| 同一份合成偶尔换个角度 | 用 `view.store` 复制当前[现场](docs/ViewFiles.md)，即一份可再次取回的编辑状态。用 `view.recall` 切换，`view.bind` 决定默认现场。设 `via=true` 可只为这条完整引用路径指定现场 |
| 同时看两个角度 | 分别开两个 `viewId`。需要 GUI 与 MCP 联动时，让两端挂接同一空间、观察者和视图名，用 `view.list` 和 `view.attach` 核对 |
| 重启后继续 | 普通打开会创建新空间。要继续上次工作，先用 `view.save` 绑定、`view.remember` 记录列表、`view.flush` 确认落盘。重新打开环境后用 `view.resume` 取回 |
| 从某条轨道进入来源 | 沿稳定的[引用路径](docs/Location.md)进入，引用者给出本次位置和成员，目标现场提供取景与工具。再用 `view.entries` 看当前现场，`view.read` 看实际返回路径 |

修改观察角度只写视图。修改作品中的摄像机或模型才写 CUT。按[绘图区](docs/Geometry.md)发布本次实际画图的边界。MCP 使用原图像素，桌面使用窗口逻辑点，拖动要沿用按下帧的映射。透视、遮挡和复杂拾取交给编辑器处理。

编辑器一次发布[本图的完整目标](docs/Automation.md#编辑器提供的图内目标)，作者无需实现分页。客户端只想改一个对象时，在 `observe` 或 `frame.targets` 的顶层传 `targetQuery={"key":完整键}`。从截图找对象用 `frame.point`。回复默认最多 64 项，不能把第一页当作全图。[按需查图内目标](docs/Frames.md#按需查图内目标)给出了续读示例。模拟器的 `--draw` 直接检查插件输出，仍可见完整数组。

## 在没有宿主源码时验证一次完整重开

分别打包计算、编辑器和公用类型。计算包不要引用只供编辑使用的类型或界面。编辑器用 target 和 requires 引用目标包。按 [Workspace](docs/Workspace.md) 在 presentation 分别用 transport 声明是否显示播放条、用 ruler 说明谁画时间尺。取景范围由 bindings 决定。格式的 request 只声明影响本次求值的字段，原生媒体按 [Observation](docs/Observation.md) 声明实际缓冲布局。

按 [视图文档示例](docs/ViewFiles.md) 保存、记住并 flush，退出拥有空间的整个进程，启动新进程后 open、view.resume。用 GUI 和第二条连接检查位置、私有工具和每层取景。再关闭进程单独改 .view 文本，重开核对。最后移除编辑器与类型包，只加载计算包，对比投影和环境的修订。不要把编辑器字段写进 CUT。

## 先决定哪些值需要共享

作品写入逻辑 Schema。视图中私用的工具、选项放在编辑器自己的 schema。需要与其他组件共同读写时，提供包在清单顶层声明 `viewTypes`。例如下列声明属于包 `demo.scope`。

```json
{"viewTypes":{"window":{"type":"object","title":"取景","fields":{"start":{"type":"number","title":"起点","default":0},"size":{"type":"number","title":"跨度","min":1,"default":20}}}}}
```

消费包在 requires 引用提供包。把下面这段放在编辑器条目内。不要再把 range 加进私有 schema。

```json
{"bindings":{"range":{"type":"demo.scope/window","instance":"main"}}}
```

在 ct_draw 中，从 view 的 range 读 start 和 size。交互提交时修改这份对象。另一编辑器也绑定 main 就能拿到同一视图、本层的最新值。创建一个同类型的 overview 实例即可独立缩放。用下列方式从另一条已挂接连接核对。viewId 归观察者所有，GUI 与 MCP 可以挂同一个视图。

```python
scope = dict(space=s, observer="author", viewId="desk")
v = c.call("view.attach", **scope)
c.call("view.update", **scope, generation=v["generation"],
       states={"main": {"type": "demo.scope/window", "value": {"start": 2, "size": 12}}})
```

为视图类型和字段填写 `title`，这样共用的表单会显示「取景 / 起点」，省去作者辨认程序键名的麻烦。假设 `i` 是此视图的合成编号，`editor` 是绑定了上述 range 的完整编辑器名，检查本连接的实际绘制输入可以这样写。

```python
shot = c.call("observe", **scope, id=i, editor=editor, request={"width":800,"height":450})
assert shot["view"]["range"]["start"] == 2
```

`observe` 回包里的 `view` 直接是本次设置对象。另一个连接可以复看同一帧，但要开始手势时，需要在自己的连接里重新 `observe`。哪怕 `frame.point` 仍返回了原图的非零 `observation`，它也只能由原连接使用。

位置由插件解释。例如 `position={"row":"a7"}`，或时间型插件的 `position={"t":12}`。临时观察第 15 秒只传 `request={"t":15}`，不要先移动视图。只有格式的 request.fields 声明了 t 才有内容时间。画面列表查 `request`。拖动仍使用同一次观察的编号。跨层只传需要的位置信息。按[定位](docs/Location.md)保留引用路径和分支，普通返回恢复原处，同步返回才反查。按[编辑器](docs/Editor.md)检查有效输入、取消、断开和重排。

## 先选一个能运行的例子

| 想实现的能力 | 从哪里开始 | 验证结果 |
|---|---|---|
| 纯计算 | [demo.scale](example/demo.scale/plugin.zig) 导出 `dial_scale` | 调用者把 0.25 乘以 100，得到 25 |
| 合成、动作、播放器和指针编辑 | [demo.dial](example/demo.dial/plugin.zig) 通过 `extern fn` 调同名函数，清单同时声明 `requires` 与 `link` | 改动 `amount` 会改变读数，关闭编辑器中线只改变该视图 |
| 整个工作区 | [demo.desk](example/demo.desk/plugin.zig) 分别实现 `gui`、`schema`、`canvas` | 低于 760 点时，监看与属性从左右排列改成上下排列 |

从 SDK 目录运行。模拟器临时链接本机代码，既不安装包，也不修改作品。

```sh
python3 -B pack.py example/demo.dial --check --lib example/demo.scale
python3 -B mock.py example/demo.dial --lib example/demo.scale --request '{"unit":"percent"}'
python3 -B mock.py example/demo.desk --service gui --input '{"width":700,"height":620,"id":1,"route":"edit","event":"","dark":false}'
out="$(mktemp -d)"
python3 -B pack.py example/demo.scale "$out/demo.scale.cti" --target portable64
python3 -B pack.py example/demo.dial "$out/demo.dial.cti" --lib example/demo.scale
python3 -B pack.py example/demo.desk "$out/demo.desk.cti"
```

`portable64` 用于符合[位码要求](docs/Portable.md)的纯函数库。库只收参数、返回结果，不调用宿主或系统服务。合成和 GUI 仍按接收端平台打包，默认本机。把库和调用者分别交付，先装库，再装调用者。打包器的 `--lib` 可传源码目录或已编译的 `.cti`，例如 `--lib "$out/demo.scale.cti"`，不把依赖包嵌入成品。模拟器需要源码目录。只有编译库时，用完整安装包在宿主内验证。若 `--check` 返回 `incomplete`，补齐缺项再测。

## Zig 入口怎么写

下面是一个独立 GUI 的完整 `plugin.zig`，配套清单为 `{"abi":49,"name":"example.only","title":"单屏","services":["gui"],"uses":["canvas"]}`。它使用已安装的画布服务，在一个观察面上显示当前图像合成。要从空配置开始选合成、改参数，可直接试用上面的 `demo.desk`。

```zig
const ct = @import("cutrans");

export fn ct_service(raw: *ct.CT, _: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const ui = c.workspace();
    return ui.root(ui.surface("art", "studio", "main"), .{});
}
```

- [工作区组件](docs/Workspace.md)按 `ui.row(&.{ ... })`、`ui.column(&.{ ... })` 组合。按钮 `ui.link("go", "编辑", "edit")` 只切到局部状态 `edit`。返回时省略 `route` 会沿用输入。写作品用公共命令和事务。
- 取字段用 `c.get(values, "amount")`，取数值用 `c.number(values, "amount")`。取字符串用 `c.text(value) orelse return c.fail("需要文本")`。判定分支可用 `c.matches(c.request(), "service", "gui")`。用 `c.object()`、`c.array()` 构造返回值。用 `c.clone(values)` 浅复制后再改，传给 `c.put` 的空指针会删除键。
- [编辑画布](docs/Canvas.md)在 `ct_draw` 内用 `ct.Canvas.init(c)` 创建。用 `c.preview()` 按需取得当前合成的投影。按下对象和起点只保存在这一次 `gesture` 里。自绘属性区的高度取 48 至 1024 间的整数逻辑点。
- 需要可替换的服务时写 `uses`。依赖具体格式、函数库、编辑目标时写 `requires`。首次安装见[入口约定](docs/Frontends.md)。不同观察者各有[具名视图](docs/Views.md)。换入口时核对选中、草稿、编辑撤销以及重开后的实际投影。

专业编辑器提供主尺时，GUI 只组合需要的播放控件。共用区间的组件引用同一实例，独立概览应绑定另一实例。详见[时间轴](docs/Timeline.md)。

## 接入顺序

先定投影的输入和输出，再选[观察方式](docs/Observation.md)。拖动预听位置可替换等待，逐样本验收用精确请求。保留一次原图得到的 frame 即可复核同一时刻。换观察者后，交互仍各自持有编辑状态。调音的样本时间、分析起点和播放器消费位置分开，音频输出线程不要等画布。两条轨道用同一组[取景和标尺](docs/Timeline.md)，无需为界面再写一份音高算法。

1. 按唯一投影定义运算。请求画幅、时间、区域由格式解释。把缩略、裁切和编码放在观察的顶层 delivery。复看请用 [frame.get 和 frame.point](docs/Frames.md)，不要重算也不要把帧编号写进 CUT。编辑器手势仍使用本视图的 observation。
   [指针](docs/Gestures.md)按下和拖动默认只确认草稿状态。只有当次显式传 `includeValues:true` 才取整份草稿。插件的 `ct_interact` 仍按原有逻辑给运行时提交结果。已知对象键时，按 `focus` 指向的数组用 `view.update` 选中，`view` 核对编辑器设置，`read` 指向要改的字段。仅为核对选择调用 `state` 会额外取回整个空间。
2. [可恢复状态](docs/Checkpoints.md)只优化跳转。先能从零算对，再加 restore 和 checkpoint。对照连续和跳转结果，换源后复测。不同历史的请求条件放进插件的状态键。
3. 计算可以直接返回或 [异步完成](docs/Scheduling.md)。等待时，同一线程可能执行其他实例。不要跨调用持有会互相等待的锁。按[预取约定](docs/Prefetch.md)处理取消、乱序和重复取样。`c.accessHint()` 的 `.single`、`.sequence` 和 `.predicted` 分别表示单次、顺序和预测取样，只用于选择保留哪些可复用的资源。
4. 桌面先用 Schema 生成控件，专业编辑器用 [ct.Canvas](docs/Canvas.md)。[外观](docs/Appearance.md)只进入 ct_draw。改变辅助线、主题、透明衬底均不得改变作品像素、采样、手势坐标和磁盘内容。
5. 先在空用户用 SDK 打包、安装并创建合成。用 GUI 修改一项、MCP 读回并改另一项，再撤销、保存、换进程重开。每个入口分别测量算法与交付。统计模式会跳过跨请求投影缓存。

**ABI 49**　先看[投影交付与资源寿命](docs/Delivery.md)。普通同步计算直接返回。后台计算可用 pending，私有设备格式见 [Metal](docs/Metal.md)。缓存只影响复用，不能改变结果。

## 插件声明与实际读取

第一次接手，建议先走完一次最小验证。用 [公开示例](README.md) 打包，安装到一个空的临时用户。通过 [MCP](docs/Tools.md) 读回一次，再通过 [桌面脚本](docs/Automation.md) 实际操作同一对象。核对修改前后的作品修订和投影。动作的运行、采纳和删除记录分开验证。删除已采纳任务的历史记录应保留作品和已采用的素材。

本版使用 ABI 49。清单、编译的插件和运行时使用同一版。插件写领域逻辑和公开格式，宿主从实际访问记录本次调用依赖。不要为动作、编辑器、投影或定位重复列字段。用 `c.byKey(rows, key)` 获取稳定对象，用 `c.at(rows, i)` 取当前位置。改行时先浅复制数组，再用 `c.setByKey(copy, key, row)`。只改动想提交的字段。直接转交给投影的数据也属于输入。不要依赖校验回调的次数，输入未变时可复用校验结果。

- [资源](docs/Resources.md)说明如何注册零个或多个可选对象。消费者依赖格式，生产者用 exports 发布。合成字段选中的对象才属于作品。生成动作可在采纳后留下独立素材。未安装的资源、空选择和来源失效须分别处理，不能自行选择同名替代品。
- [编辑界面](docs/Interface.md)说明怎样通过 slot 提供可移除的嵌入编辑器。选择、游标和悬停只属于观察者。卸载第三方编辑器后，要能用另一个编辑器继续操作原合成。
- [投影](docs/Projection.md)和[视频](docs/Video.md)说明部分读取及预取。预取可能取消、重复或乱序，临时状态随时可被回收。不要因播放、绘制或校验写入外部持久状态。每个采样结果都应与冷算一致。

多层引用见[引用定位与返回](docs/Location.md)。引用字段用 `locate` 声明位置关系。复杂映射在引用者实现 `ct_locate`，与渲染共用换算函数。插件不用维护返回栈。SDK、运行组件和应用使用同一构建，运行组件随应用安装。独立调音软件仍单独开发。接入时把分析起点与作品秒数的换算和渲染放在同一函数，反查沿用进入的分支。测试两次引用同一来源、同时打开两个视图、局部换序后返回、音频预读和单次取样的游标一致。

## 并发编辑与来源定位

先读[计算、提交与观察](docs/Execution.md)。宿主会同时调用同一个包。两位编辑者可在不同时间、不同修订上取同一份声音。每条播放流自己维护滤波历史，模型权重和只读样本可以共享。分析完成只交付候选值，让宿主根据真实读取复核。不要跨调用保存 CT 指针、借用的输出或当前视图。调音内核和独立工程继续单独维护。

成功的定位应答包含开始计算时的修订。若同时有人修改无关字段，定位仍可能成功，答复时最新修订已前进。写入前再读目标。定位输入改变时注意区分 StaleInput 和 StaleRevision，详见[并发定位](docs/Location.md#在定位期间还有人在改作品)。

在两个桌面附着连接上做一次慢计算。让第一个请求真正进入插件后才开始计时，第二个连接修改另一条轨道并读回。同一条连接上的手势保持顺序。再改动第一条轨道真正依赖的输入，确认旧结果没有覆盖它。测试验证编辑能继续时要读作品值和修订号，仅仅连通没有证明写入生效。

跨合成定位传 `"member":{"collection":"tracks","key":"vocal"}`，按所在投影真实公开的集合名填写。分支键用于再次选择，label 只供显示。轨道按[分轨契约](docs/Audio.md)取所需时间窗。只需要图层样式时用[分层请求](docs/Layers.md)，实际点选另取有效像素。视频和图片按[区域读取约定](docs/Video.md)处理整帧回落。公开协议和示例在[详细约定](docs/Spec.md)。

定位时用 byKey 按身份取行，按位置读取则用 at。测试中同时改一次无关备注和一次实际参与定位的参数，前者仍可跳转，后者应拒绝过期结果。

需要随进入路径选中音轨时，按[编辑器说明](docs/Editor.md#进入来源时的初始选中)声明 focus。定位可用 [mock.py --locate](docs/Mock.md) 离线检查，接入后用 observe 的 stats 核对取样窗口和所选音轨。

## 连接运行时

在[运行与编辑约定](docs/Runtime.md)中选择独立进程或附加到现有桌面。

**第一次连接**　可单独移动整个 `Cutrans 0.49.app`。桌面和 `Contents/MacOS/cutrans-headless` 均使用应用内的 LLVM 组件，无需设置 `CUTRANS_RUNTIME` 或安装开发工具链。只有在应用外单独运行裸程序时才需要指定库文件，例如在发行目录运行 `export CUTRANS_RUNTIME="$PWD/Cutrans 0.49.app/Contents/Resources/Runtime/libcutrans-llvm.dylib"`。库文件旁须有同名的 `.sha256` 文件。查询引用候选用 [candidates](docs/Objects.md#查询表单候选)，播放作品见[播放器选择](docs/Runtime.md#选择播放器)，按编辑设置监听见[按视图试听](docs/Runtime.md#按视图试听)，桌面脚本见[窗口操作](docs/Automation.md)。

**0.49 桌面接口** 先读[自动生成、组合控件和局部自绘](docs/Interface.md)。新增布局时只声明 ui，音符、增益及动作仍由原有 Schema 定义。专用画布可以调用 ct_draw 和 ct_interact，其余控件由宿主生成。

Pitch Studio 可以继续独立开发。采样率转换和分块一致性可以在内核完成。音频输出、异步分析和跨采样率验收以相应构建的实测记录为准。不要为了试面板改写调音内核。

## 可以先定下来的内容

1. 合成的逻辑结构体只放作品数据。投影只放其他合成需要的结果。当前选中的音符、缩放和拖动过程放在观察者自己的界面状态里。专用编辑器以目标插件公开的逻辑 Schema 为准。
2. 音符等可换序的对象列表声明 `identity: true`。每行的 `$id` 随对象保持，位置、名字和音高都可以变化。跨合成只引用对方公开的投影及其集合中的键。换成另一份同样含有该键的来源时，也要显式重新选中成员。
3. 用 Schema 写明可取值、初始值和单位。以下字段声明足以生成一格带单位、可拖动和复位的数值栏。这里的 `default` 表示新建时的初值，`neutral` 表示复位到哪里。只有显示精度会影响界面读数，存储值不会按显示位数截断。

```json
{
  "type": "number",
  "title": "增益",
  "min": -36,
  "max": 12,
  "default": -3,
  "neutral": 0,
  "unit": "dB",
  "display": {"decimals": 1, "plus": true, "sensitivity": 0.25}
}
```

通用面板覆盖数字、整数、文本、枚举、开关、嵌套对象、引用和带稳定键的列表。普通数组可用 JSON 编辑。多选时，拖动在各自原值上做增减，键入一次覆盖所有选中值。合成自身的参数单列。钢琴卷帘、波形或曲线可以放进 canvas，作者继续维护领域内的绘制和命中逻辑。

## 求值与试听

假设你要单独检查一条人声。用稳定键在当前视图选中这条轨道，共用这次选择的编辑器绑定同一实例。在 `editors.<键>` 声明 `"as":"av","presentation":{"monitor":true,"transport":true,"ruler":"none"}`，即可请求显示播放条，省去外部时间尺。只需声音时可用 `"as":"audio"`。普通音画观察和连续监听共用采样函数。`ct_draw` 收到 `signal:"audio"` 时直接交回 `{pcm,channels,latency}`，省去图像和音画外层。内容时间以请求中的 `t` 为准，投影格式需要它时须显式声明。独立测试可先跑[监听示例](docs/Editor.md#只让当前视图静音)。

在两名观察者的视图中，只有一人打开独听。用同一组 `space`、`id`、`editor`、`observer`、`viewId` 分别发 `observe` 和 `playback.start`，每次只测其中一个视图。只给前者的 `request` 加 `"signal":"audio"`。另一人听见的声音、下游投影、导出样本和作品修订都应保持不变。要听作品本身，播放时省略后三个字段，按需指定 `player`。

把 `c.state()` 当成随时可丢弃的计算资源。不同执行者可能同时求同一合成的值，分别持有可变状态。动作读取上游时，也可能在动作返回前再次进入渲染。不要在全进程按合成编号共享一个可变的 Stream。每次 `need` 和配套 `read` 由同一执行者完成。缓存丢失后重算应得到相同声音。同一次预览的连续画面可以复用自有资源。每条执行线程持有独立状态，任何一帧都可能从空状态开始。把需要跨次复用的分析结果放入素材，由逻辑字段引用。参见[后台分析与采纳](docs/Jobs.md)。

分析起点为上游第 12 秒、分析率为 48 kHz 时，起点对应上游第 576000 帧。上游第 13 秒对应分析段内第 48000 帧。按内核返回的区间加回 576000，再按上游时间取原声。先用有符号帧号算交集，范围外补零。输出率改变时按绝对输出帧推导采样位置，保留重采样需要的邻域。1.3 秒与 1.64 秒都只适用于具体参数组合。

验收时，同一输出率内比较整段、不同块长、乱序起播和跨剪口拼接。覆盖 44.1、48、96 kHz，非零分析起点、变调、伸缩与尾部。接回桌面后另测长连音首次供音、40 秒连音末尾修改、输入到听见变化的延迟和欠载次数。两个阶段分别报告。回调中记录的首个新修订时间只算到音频设备取数。扬声器实际出声还包含设备缓冲和转换时间。

## 画布和通用面板

钢琴卷帘放在一个 canvas 里，旁边的开关、数值旋钮和音符列表按[界面约定](docs/Interface.md)声明即可。画布交互从 [observe 返回的 observation](docs/Gestures.md) 开始。坐标使用这次图像的像素，局部音符时间和上游时间由插件换算。拖出画布后松手采用最后一次有效位置，取消和断开不提交。把音符键写到视图里，音高、时长和音素仍写到合成里。MCP 的 read、patch、write 和 GUI 走同一份作品校验。改音符时带上最初的 revision，避免用新读到的修订号掩盖冲突。

## 交给另一位作者前

用全新目录导入一份环境副本，打开同一个合成的两份视图。查出候选，改一条记录，换序后再读回。确认另一窗口选中对象没变。把试听请求拆成多块，比较与整段的样本、声道和开始位置。然后在播放时连续改一个无关备注和一个真正影响声音的值，分别记录跳过次数、切换次数和设备实际收到的结果。亮暗主题都看一遍，至少缩小到 840 × 600 点检查菜单、列表和松手行为。示例项目内不要包含依赖宿主开发目录的绝对路径。

自定义整个窗口、另写控制台或其他协议时可使用 [独立前端](docs/Frontends.md#自己开窗口或接另一套交互协议) 和 `ct.Frontend`。只改公共组件布局时可直接提供 gui、schema 或 canvas 服务。

## 单点编辑和对齐

使用稳定对象数组时，在自绘编辑器的视图内声明 local 选择字段。需要与检查器共享主对象时在编辑器上声明 focus。按下记住身份、起点和当时的坐标轴，松开后只修改真正变化的字段。清楚标明批量操作的首尾和计数规则。若用户给出了封闭范围，数量不符、对象丢失或超范围时整笔拒绝。不要按新下标寻找替代行。详见[选择与引用链](docs/Views.md#选择与引用链)和[时间的来源](docs/Timeline.md#时间的来源)。

主题色、材质和文字层级由呈现端解释。请复核两位操作者用不同主题查看同一投影，结果一致。控件的布局与语义应支持不同窗口宽度，图内按下与命中目标使用相同坐标，不把编辑辅助线写进输出。
