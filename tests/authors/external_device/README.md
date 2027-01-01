# 海岸线 · 两个合成共用一个 Quartz 位图池

在 Apple 芯片 Mac 上，只用冻结 SDK 编写 Zig 包。首次打包前保存了[首稿 SHA-256](first-draft.sha256)。签名应用与配套运行服务只用于联调。复验从空用户安装 `gui`、`mcp` 及必要依赖，作者包用 SDK 的 `pack.py` 依次打包。两个合成在打包时均通过 `--lib` 引用已经编译的库。

在仓库根目录运行，`task` 取本次登记的任务名，`release` 取包含 SDK、应用与 Plugins 的同批冻结目录。下面的命令只需要这两个变量。

```sh
python3 -B tools/dev_task.py run "$task" -- python3 -B tests/authors/external_device/verify.py "$release"
```

[复验脚本](verify.py)要求 macOS arm64、Zig 0.17.1 与 Python 3.9 以上。编译、用户、环境和原始控件表都在任务 scratch 下的临时目录中。成功后在任务 proof 中查看 `result.json`、`poster.png` 和 `pool.png`。报告包含源码与 CTI 摘要、RGBA 摘要、逐阶段计数、宿主进程占用和桌面读数。CTI 摘要按整个文件计算，实例摘要另取运行时给出的 `entries[].digest`。

## 从哪里读数

- [horizon.quartz](horizon.quartz/plugin.zig) 调用 CoreGraphics 创建 RGBA 位图。数据地址传空，由 Quartz 提供存储。每张图的票据按系统返回的实际行字节数乘高度计量，2048 B × 256 行即 524288 B。共用的 RGB 颜色空间没有可用的尺寸查询，只登记一个未知对象。上下文的私有实现开销没有纳入已知字节。
- [horizon.paper](horizon.paper/plugin.zig) 和 [horizon.mirror](horizon.mirror/plugin.zig) 共用[取样代码](print.zig)。各自用 `c.linked` 取得提供者的调用上下文，借一张独用的可写图，按正常或反向的横坐标取样并交付独立输出。归还后不再读取原地址。池有 8 个槽，超出容量时报错。本次只验证两张同时使用。
- 请求参数 `probeMs` 是测试用的暂停窗口，默认 0。非零时把暂停放在绘制完成、复制到输出之前，每 10 ms 检查取消。脚本等到计数确认借用后再操作。慢请求和快请求分别来自两个空间，落日横坐标为 320 px 和 150 px。若并发时误用同一张可写图，后一次绘制会改变慢请求的像素。两者都和单独计算比对。
- 在 `sameProjection` 对比两个观察者取得相同投影的结果，检查只借过一次。缓存与输出的合计用 `uniqueBytes = currentBytes + outputBytes - sharedBytes`。其中 `sharedBytes` 是投影缓存和输出都持有的字节。另开 `stats:true` 强制计算，再查真实借用次数。实例、临时区、输出和原生池快照分别记录。原生池的这些像素已经登记过票据，不能二次加总。
- 在 `twoConsumers`、`oneLeftBeyondDelay`、`lastReturned` 和 `idleTimer` 依次看两份借用、一份借用、全部归还和自动收缩。先断开短请求，再等 1.1 秒，超过 900 ms 的闲置门槛时，只要另一份借用仍在，原生池就保持一张在用和一张闲置。最后归还后才启动闲置计时。`observedIdleMsAfterReply` 从客户端收到回复算起，受传输和轮询影响。
- 对比 `warning`、`critical` 和无参 `runtime.trim`。收缩后再计算会重建图并复用同一实例。销毁后再算会新建实例。仍在保留的旧帧必须能按编号取回原始像素。清理缓存并释放帧号后，再查输出、临时区和实例是否归零。
- 把实例预算设为 0 和 524288 B。前者直接拒绝借用，后者能分配控制对象，剩余预算不足以容纳第一张图，触发构造失败。只有得到 `.budget` 时改用调用临时区托管同一套原生对象，归还时连同未知票据一并清理。
- 离屏桌面在 CUT 页把落日坐标从 320 改到 200，进入运行资源页查看实例明细，再点收缩和清理。新 MCP 进程核对修订 3、取景裁切和像素，改回 320 后撤销，保存并再次换进程确认修订 5 的内容。

## 接入记录与范围

首编时本地颜色票据变量与绘图函数重名。第二次编译发现 Zig 把 `@min(left, 10)` 推导为 4 位无符号数，乘 1000 换算为微秒前须显式声明 `u32`。初次桌面截图还暴露了非等比拉伸，已改为居中裁切，并增加方形取样的逐行比对。SDK 的实例与计量说明足以完成这些操作。

这里实测的是系统原生库的 CPU 位图。未测 GPU 显存、持续系统压力、跨平台执行或更高并发。手动内存压力操作只覆盖一次清理。报告中的 `rssBytes` 是进程驻留集，`pressure.processBytes` 是系统物理计费，两者都包含其他开销，不宜拿它们的差值判断某张图是否归还。
