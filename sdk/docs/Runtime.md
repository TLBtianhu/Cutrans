# 0.49 播放、素材和编辑契约

**0.49 视图文档**　[独立保存、文本编辑与进程恢复](ViewFiles.md)。临时视图可按需绑定文件。编辑器可拆成独立包，只在需要它的观察者处加载。

先读[独立服务与首次安装](Frontends.md)和[观察者与视图](Views.md)。0.49 的 GUI、MCP、Schema 呈现、Canvas 取景和编码器都需单独安装。只有基础命令 run 和首页可直接用于空机安装。业务插件继续使用单一投影及公开逻辑声明，作品不记录所选 GUI。

磁盘环境使用 `cutrans.environment/1`，内存快照使用 `cutrans/49`。交接时带走完整的[环境文件夹](Environments.md#环境文件夹)。作品保留合成编号与二进制素材。播放器只解释指定投影，跨层时间关系由[引用者](Location.md)定义。

## 无窗口运行时

用 `cutrans-headless serve` 持有一个运行时。启动时无需安装任何插件，既不打开窗口，也不要求 MCP。拥有者保持标准输入开启，可随时按 `run` 的格式逐行发送 JSON，例如 `{"op":"service.list","args":{}}`。收到首条命令的响应时，本地连接入口已经就绪。同一 `CUTRANS_HOME` 同时只能有一个入口持有者，桌面和 `serve` 使用同一套本地连接。

- `cutrans-headless run --attach` 把基础命令发给该运行时。每条连接各自按序响应，多条连接可同时工作。无需 GUI 或 MCP，仍可安装、启用或更换服务。
- `cutrans-headless mcp --attach` 使用该运行时启用的 MCP 服务。未安装或已停用时返回服务错误。两种 `--attach` 在找不到运行时时都直接失败，不会另开空间。`run --isolated` 仍为独立进程。
- 关闭一个客户端只释放其挂接和未提交手势。最后一个窗口或客户端离开后，`serve` 仍持有编辑空间、具名视图和运行中的任务。新连接可以用原来的 `space` 和[视图标识](Views.md)重新挂接。

要结束运行时，先等需要保留的请求返回，再关闭拥有者的标准输入。运行时停止接入，收回客户端，等待保存完成并退出。检查拥有者退出状态以确认成功。空间和视图随进程释放，已保存的作品保留在磁盘环境中。

## 运行时资源

`runtime.resources` 用空参数对象只读查看本进程的[插件运行实例](Instances.md)和音频设备。`runtime.trim` 用空参数对象时销毁闲置实例，并向空闲音频设备发出关闭请求。两者覆盖同一进程的全部编辑空间，不需要先打开空间。桌面「任务 → 运行资源」使用相同的查询和回收操作。

传 `{"level":"warning"}` 请求闲置实例[收缩](Instances.md#内存压力与闲置收缩)并让预测退让。传 `{"level":"critical"}` 可以清理闲置实例及可丢弃的结果。手动回收不改变系统当前的压力等级。两种操作都不会强行销毁正在借用的实例或更改作品与视图。下次需要时可以重建已经释放的数据。

```python
before = c.call("runtime.resources")
after = c.call("runtime.trim")
print(before["idle"], after["trimmed"], after["idle"])
print(after["deviceTrimRequested"], after["device"]["state"])
```

`trimmed` 是本次回收的实例数。设备空闲且已发出关闭请求时，`deviceTrimRequested` 为真。关闭在后台完成，返回时仍可能显示 `closing`。稍后再查 `runtime.resources`，确认同一代设备的 `state` 已为 `closed`。有其他连接同时申请或归还时，前后两次闲置数量的差可能与 `trimmed` 不同。

两条命令默认只带下表的全局摘要。加 `instances="all"` 可在同次回复中取得所有 `entries`。只读命令还可按提供包、实例号[筛选和翻页](Metering.md#读摘要明细或一页)。每行列出进程内实例号 `instance`、提供包 `provider`、含依赖的版本摘要 `digest`、种类 `kind`、借用模式 `mode`（`shared` 或 `exclusive`）、状态 `status`、当前借用份数 `leases`、当前的 `bytes` 与组成它的各项来源。原始借用键不写进报告。

| 顶层字段 | 如何读数 |
| --- | --- |
| `creating`、`active`、`idle`、`shrinking`、`destroying` | 创建中、借用中、闲置、收缩中、销毁中的实例数。五种状态互斥。`limit` 为总数上限 |
| `waiting`、`cancelled` | 当前等待创建的调用数和累计因取消放弃申请的次数。取消一个等待者不会中止其他调用所需的创建 |
| `leases` | 当前未归还的借用总数。一个共享实例可同时有多次借用 |
| `requests`、`hits`、`creates`、`failures`、`waits`、`rejected`、`evictions`、`destroys` | 累计申请、命中、创建、构造失败、等待、拒绝、淘汰、销毁次数 |
| `bytes`、`activeBytes`、`idleBytes`、`shrinkingBytes` | 实例总量、借用中、闲置和收缩中保留量。总量还含创建、销毁中占用。同一实例多次借用只计一次 |
| `managedBytes`、`knownBytes`、`estimatedBytes`、`unknownCount` | 分配器字节、外部已知字节、估计字节、未知对象个数。bytes 合计前三项，未知量按个数显示 |
| `peakBytes`、`budgetBytes` | 实例峰值和保留预算。实例之外的调用、输出、进程常驻内存和驱动占用另计 |
| `scratch`、`detached` | 调用临时分配，以及原分配者已归还但独立持有者仍在使用的底层存储。分别记录 bytes、peakBytes 和来源 |
| `cache` | 投影缓存的 currentBytes 包含 tableBytes 和 inFlightBytes。outputBytes 记录正在使用的输出缓冲，其中 sharedBytes 同时计入缓存。两部分合并时只算一次共享部分。独立计数器在并发变化期间可能取自略有不同的时刻 |
| `idleMs` | 超出闲置保留量的实例在后台回收前可闲置的毫秒数 |
| `device` | 与 `playback.list` 中的同名对象含义一致，见[首次播放计量](#首次播放计量) |

进程默认给可复用实例分配物理内存的八分之一作为保留预算，封顶 8 GiB。实例总数最多 1024。空间不足优先回收闲置对象。超过 128 MiB 的闲置保留量默认 60 秒后可回收。卸载指定版本时，仍在使用的对象等归还后再释放。预算在实际分配时检查，调用方的预检提示不计入占用。

用十进制字节数设置 `CUTRANS_INSTANCE_BYTES`。0 表示不保留实例，临时计算和独立投影仍能运行。`CUTRANS_INSTANCE_IDLE_MS` 调整闲置等待毫秒数。SDK 模拟器通过 `--memory-budget` 设定，默认 128 MiB。平台的 RSS 和物理计费与上述业务统计分别查看。

## 连续播放

播放会话保存在运行内存中。发起者给出空间、合成和内容时间，选择[作品播放](#选择播放器)或[按视图试听](#按视图试听)。GUI 和 MCP 能共同观察或分别试听，窗口刷新频率不决定音频请求频率。音频线程只消费已备好的 PCM。插件的运算可能与前端绘制、后台任务、其他版本并发执行。不要依赖全局可变数据、顺序回调或永久保存宿主借出的指针。按内容时间回答任意连续或不连续的区间，同一段拆块或整段取样应一致。计算需要前瞻时按 Audio.md 传递，不能二次平移时间。播放状态不进合成、投影和历史。

读取对象、字段和顺序的操作由宿主追踪。编辑时运行端可继续消费固定版本，准备好下一版再切换。旧样本还有余量时，先从设备当前游标准备连续的新样本，再一次完成切换。新样本已覆盖旧样本的末尾时无需等满。自动保存、素材导入和分析不应占用设备回调。设备欠载和界面卡顿分别记录。

播放中改增益或换歌手时，生产线程用新旧修订在**同一内容时间**的采样做短交叉淡化。48 kHz 下通常用 256 帧，约 5.33 ms。第 k 帧的新版本权重为 k/N，k 从 1 到 N，N 为实际过渡帧数。最后一帧完全来自新版本。如果准备期间设备已经前进，生产线程按新游标重新对齐，重叠不足时缩短。没有足够重叠时无法保证连续性。设备回调只取已准备好的音频。跳转、主动切换播放器、作品本身的剪切、observe 与导出都保留原始采样。

用 playback.status 或 playback.stop 的 firstUpdateFrame 找到第一次更新在设备输出中的起始帧号，firstUpdateNs 是对应回调距启动的纳秒数，firstBlendFrames 是此次过渡实际占用的帧数。跳转、直接切换和没有更新时，过渡帧数为 0。复核时用这三项分开测量听到变化的等待时间和过渡长度。

### 首次播放计量

[提前取样](Preparation.md)的任务状态 `prepared` 表示本次后台计算完成。播放流的 `phase=preparing` 表示已经请求播放，设备尚未消费本路内容。设备可以同时预备，也可以一直关闭。单独调用 `runtime.prepare` 不会打开设备。

同一进程的播放流可以使用同一个输出设备，每路独立计时和取样。设备可以在最后一路离开后短时保持运行。设备在空闲期间也会收到回调。判断某路声音何时开始，要看这一路的 `firstCallbackNs`。

传入 `lengthFrames` 可以[试听指定区间](Monitoring.md#定长试听)。准备期间查看 `waitingFor` 分辨首块、设备挂接和本路首次取样。进度以 `consumedFrames` 为准。完成或手动停止分别查看 `completedNs`、`stoppedNs`。

`playback.status` 和 `playback.stop` 给出单路计量。`startedNs` 是发起这路播放时的单调时钟读数。下表的其余时间均为相对它的纳秒偏移。未记录的时间为 `null`。

| 字段 | 记录时机 |
|---|---|
| `producerNs`、`firstRenderNs`、`firstBlockNs` | 生产线程进入、首次尝试渲染、首块通过校验的 PCM 就绪 |
| `deviceGeneration`、`deviceReused` | 本路使用的设备代次，以及是否沿用了正在启动或已运行的设备 |
| `deviceAttachedNs` | 已将本路队列接入输出设备 |
| `firstCallbackNs`、`stoppedNs` | 设备首次取用本路样本、控制端发出停止 |
| `firstSignalNs` | 设备首次取到本路非零样本。连续静音时仍可有回调，值保持 `null` |

用 `playback.list` 或 `runtime.resources` 查看进程的 `device` 对象。它记录最近一次启动设备的过程。每次尝试启动都会增加 `generation`，请先核对它与流的 `deviceGeneration` 相同。设备的 `requestedNs` 是本代起点的单调时钟读数，设备其余事件都用相对本代起点的纳秒偏移。

| 设备字段 | 含义 |
|---|---|
| `state` | `closed`、`opening`、`starting`、`running`、`closing` 或 `failed` |
| `streams`、`idleNs` | 当前接入的队列数，含草稿试听。闲置保留时长以纳秒表示，默认 5 秒 |
| `creates`、`starts`、`closes`、`callbacks` | 实例创建成功、启动成功、释放完成和实际回调的累计次数 |
| `openNs`、`createdNs`、`initNs`、`openedNs` | 开始打开设备、实例创建完成、开始初始化、初始化完成 |
| `startNs`、`startedNs`、`firstCallbackNs`、`closedNs` | 发起启动、启动成功返回、首次设备回调、关闭完成 |
| `error`、`statusCode` | 错误名和系统错误码，未记录时为 `null` |

例如初始化耗时为 `(device.openedNs - device.initNs) / 1000000` 毫秒，需要两个时间点都有值。比较设备和播放流时先对齐时钟，设备启动返回时刻为 `device.requestedNs + device.startedNs`，播放流接入时刻为 `stream.startedNs + stream.deviceAttachedNs`。声音计算与设备准备可以并行，耗时会重叠。设备首次回调可能早于启动返回。若短试听停止时仍无取样，分别检查首块、设备启动、队列接入和该路的首次回调。设备取到样本后，扬声器出声还有额外延迟。

## 编辑和检查

按 Objects.md 声明 local。候选从目标合成的逻辑根读取，花括号在当前表单同级字段求值。观察者的选中只写视图。切换父对象需同时处理后代选择，目标重复使用相同的局部键也不能隐式改指。跨合成只用公开 member。公共控件按语义负责材质、聚焦及按下反馈，插件不需要把配色写入作品。

打包和模拟要使用同一份布局检查规则。缺少依赖的静态预检不等于已通过真实链接。使用同名插件和合成、换序、删除以及两个观察者分别测一次。自动化使用语义目标，文字只用于展示，空间点选仍由观察图定位。

## MCP 例子

```python
# c 是已连接的 Client，space 是 open 返回的空间编号。
s = c.call("playback.start", space=space, id=1, t=0.0, silent=True)["session"]
try:
    print(c.call("playback.list")["sessions"])
    print(c.call("playback.seek", session=s, t=1.25))
    print(c.call("playback.status", session=s))
finally:
    print(c.call("playback.stop", session=s))
print(c.call("env.status", space=space))
print(c.call("env.flush", space=space))
```

start 可自选唯一的 session 名。silent 仍会经过实际设备回调，输出前静音，不能代表扬声器延迟。stop 释放会话。同一进程内的另一个操作者可通过 list 获取 session，直接观察或控制，无需重复启动。`viewers` 为全部桌面挂接者数量，`followers` 只统计其中只读跟随的窗口。桌面跟随默认只读进度，切换到[共享控制](Automation.md#真实窗口的脚本)后可操作原会话。关闭空间会释放相关播放会话。未落盘前不要复制环境目录。

## 按视图试听

用 `view.create` 创建或用 `view.attach` 挂接目标视图。`playback.start` 需同时给出完整 `editor`、`observer` 和 `viewId`，三项都在顶层，不能再传 `player`。视图的当前合成须与 `id` 相同。下面假设已安装[测试脉冲](Editor.md#只让当前视图静音)，`i` 是该合成编号，另已装好 MCP 和音频编码服务。

```python
key = dict(space=space, observer="alice", viewId="headphones")
c.call("view.create", **key, id=i)
source = dict(**key, id=i, editor="demo.pulse/lamp")
c.call("view", **source, settings={"mute": False})
block = c.call("observe", **source, request={"signal":"audio","t":0,"frames":8})
stream = c.call("playback.start", **source, t=0, silent=True)
try:
    c.call("view", **source, settings={"mute": True})
    print(c.call("playback.status", session=stream["session"])["monitor"])
finally:
    c.call("playback.stop", session=stream["session"])
    c.call("view.close", **key)
```

`silent=True` 让设备端静音，适合核对计量。视图中的 `mute` 则影响编辑器实际生成的采样。指定的编辑器没有声明监听能力时会报 `MonitorUnavailable`。监听只取已提交的设置，单独取声不占用画面手势。状态中的 `monitor` 包含 `editor`、`observer`、`viewId` 和本次监听的 `generation`。这个计数跟踪监听输入的变化，和视图更新的版本号、作品修订各自独立。切换试听开关后，下一批采样可采用新的只读快照，不要求作品修订改变。

原监听来源失效时，运行时停止这条流并保留 `error` 和最后的计量，直到调用 `playback.stop` 释放会话。要继续试听，请确认视图的当前目标和可用编辑器，重新启动会话。

## 资源和时钟

同一运算实例在一份只读快照上连续取图时，运行端可以保留写入 state 的自有资源。使用 resource 传递由插件独立持有的对象，填真实成本并提供释放函数。资源要自行持有依赖，不能引用 CT、CTV、输入指针、工作区、其他临时句柄或上一次的请求内存。临时字节缓冲区不跨帧保留。缓存可以在任何请求前被丢弃，冷启动和连续取图必须得到一致结果。内存占用、快照变更、关闭和换源都可能导致缓存失效。

GUI 可以异步准备，preparing 表示尚未完成预热。MCP 的 start 默认等到准备好，便于立即发现插件错误。正常播放由设备取样推进，修改后以新的样本开始送达设备为准。queuedFrames 是最近报告的队列长度，missingFrames 是设备缺失的采样帧数，underruns 是没有补足的回调次数。revision 记录渲染端采用的修订，observedRevision 记录控制端最近提交给播放会话的修订。两者可以短暂不同。附加连接在独立线程处理命令。主线程等待事件、原生弹窗或 GPU 时，已开始的声音和 MCP 编辑可以继续。每条连接依次执行自己的命令，其他连接可以同时编辑。见[计算、提交与观察](Execution.md)。

## 选择播放器

作品播放时，`playback.start` 省略 `editor`、`observer` 和 `viewId`。显式指定 `player` 时优先使用指定的适配器。省略时，原生音频或音画直接读取声音。其他投影先选合成包自己提供的匹配音频播放器，其次选唯一适用的外部播放器。查不到声音会报 `NoAudio`。多个同等候选会报 `AmbiguousPlayer`，应在插件清单里按 `player.for` 和 `player.as` 核对后，传入具体包名。普通 `observe` 省略播放器仍读取合成的原投影，分轨不会自动混成一路。

## 核对一次观察实际取了什么

`observe` 的顶层参数 `stats=True` 可用于普通投影、播放器和编辑器。只统计这次观察触发的投影求值，它不进入插件 request。为测到这次真实渲染的过程，会跳过跨请求投影结果缓存。同次求值内部仍可复用，解码器等状态也可能保留。没有请求此项时不收集。

```python
r = c.call("observe", space=s, id=extract_id, stats=True,
           request={"t": 0.125, "rate": 44100, "frames": 133})
for step in r["stats"]["samples"]:
    print(step["id"], step["request"], step["memoHit"], step["bytes"])
```

renders 是实际渲染次数，memoHits 是这次求值中复用同合成同请求的次数。samples 按完成顺序列出前 128 项，depth 从零起算。后面还有记录时 truncated 为 true，总数仍统计完整。检查 request 中由格式定义的成员、区间和区域，就能区分按需读取与整份读取。bytes 按各次渲染结果所含的二进制缓冲字节累加，命中复用时记 0。同一缓冲经多层转交可能重复计数。该数值不能用作内存峰值、解码耗时或磁盘流量。编辑器只画逻辑、没有取投影时可以是 0。

## 并发启动和停止

桌面上，一条连接等待 playback.start 的首块时，其他连接仍可编辑或停止这条流。预热期间被停止的调用返回 PlaybackStopped。停止先撤出会话并静音，后台回收计算资源。桌面同时托管上限为 64 条流，含尚未回收的流，达到上限会返回 TooManyPlaybacks。
