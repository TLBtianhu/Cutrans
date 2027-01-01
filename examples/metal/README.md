# 晚霞与海面

这三个包演示 [Metal 纹理交付](../../sdk/docs/Metal.md)和[运行实例](../../sdk/docs/Instances.md)。先创建“晚霞”，新建“冷暖对调”并把“原画”指向晚霞。再叠一次冷暖对调，来源选第一次的结果。舞台选“纹理监看”，通过 MCP 观察时传 `player="atelier.monitor"`。

| Zig 入口 | Apple 平台桥接 | 作用 |
| --- | --- | --- |
| [atelier.sunset](sunset/plugin.zig) | [生成画面](sunset/platform/apple.m) | 定义 atelier.surface。按请求宽高写入二维私有纹理，原点在左上，四通道 RGBA8Uint，RGB 为显示用 sRGB 码值，Alpha 为 255 |
| [atelier.duotone](duotone/plugin.zig) | [调色](duotone/platform/apple.m) | 让 GPU 等待上游事件，直接读同一张私有纹理，按比例交换红蓝码值，写入新纹理 |
| [atelier.monitor](monitor/plugin.zig) | [监看](monitor/platform/apple.m) | GPU 把结果拷入共享纹理，核对整条命令链，再用 getBytes 写入终端 RGBA8 缓冲 |

## 为什么两次调色只创建一条管线

[Device.h](Device.h) 在第一次真正用到时申请共享实例。宿主区分调用包和它所依赖的代码版本。包内用设备的 registryID 和着色器源码区分实例。更改调色强度、画幅或来源，需要分别计算像素，仍能使用同一套命令队列和计算管线。示例限制每条队列最多同时有 16 份命令缓冲。

## 一帧的分配和归还

[Device.h](Device.h) 用实例分配器创建 `AtelierState`。它包含分配器地址、队列与管线地址和两张外部票据，在 64 位平台占 40 B。票据是给分配器的一条登记，标记实际分配发生在 Metal 驱动内。队列和管线没有可单独归属的公开字节数，分别用 `CT_EXTERNAL_UNKNOWN` 记录。普通监看器只创建队列。三个包都已使用时，`runtime.resources` 的实例部分应显示 120 B 和 5 个未知对象。再次借用同一条管线不会增加这些数字。它们不足以推算整个驱动的占用。

[渲染](Pipeline.h)时，每个调用都有独立的命令缓冲、完成事件与输出纹理。SDK 的 `CTMetalPublish` 从 `allocatedSize` 取得 Metal 报告的纹理分配量，按投影资源登记。输入和显示别名都沿用原分配。监看器需要的终端像素单独使用 `c->buffer`。这些输出由接收方持有，无需再给实例加一份开销。

借用结束和 GPU 完成可能发生在不同时间。提交前，`publishPass` 通过 `retain` 给已有票据各取一份独立引用。同步入口退出时归还实例借用。如果清理闲置实例时 GPU 仍在工作，命令缓冲会持有实际对象，宿主把相应票据计入 `detached`，直到最后一条使用它们的命令完成。完成处理器只释放票据引用，不访问调用表和实例。发布前遇到错误时主动归还，并关闭完成处理器中的归还路径。有的驱动丢弃未提交的命令时也会调用这个处理器。

借不到实例时先检查取消状态。若仍需要结果，按同一条创建路径，改用本次调用的 `c->memory` 临时持有设备对象。创建失败时释放已分配的部分并报告原因。示例只接受同一设备上约定的像素格式。

## 复核

在仓库根目录运行，使用已登记的任务和同一构建的公开 SDK、签名应用、服务包。编译平台桥接需要 [llvm-link](../../sdk/docs/Platforms.md)，测试会查找开发工具目录，也可用 `CUTRANS_LLVM_LINK` 指定。安装后运行无需编译工具。

```sh
d="out/releases/Cutrans 0.49 · 构建 116"
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/delivery/metal_chain.py \
  --sdk "$d/SDK" --app "$d/Cutrans 0.49.app"
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/delivery/metal_stage.py \
  --sdk "$d/SDK" --app "$d/Cutrans 0.49.app" --headless
```

[原生测试](../../tests/system/delivery/metal_chain.m)让两个读者从同一张原图分别调色，检查两次提交的命令、事件和纹理均独立。先回收生成与调色实例，释放原图和一份不用的结果，再读另一份。模拟拒借时也逐字节比对输出。在拒借、成功借用和提交前分别模拟取消，检查没有新命令提交，也没有遗留借用。用真实的 Metal 共享事件暂时阻止队列完成，验证释放实例后两张票据仍在，放行后归零。另测分配、持有和提交前后登记失败。故意拒绝持有、提交无效纹理和输入不兼容格式时会打印预期的错误。

[签名应用测试](../../tests/system/delivery/metal_chain.py)在临时副本追踪三次私有纹理交付、一次终端等待回调及四次释放。并行试验让两个连接在各自的空间调另一张图。两次都借到同一条调色管线后，先让生成器的 GPU 命令停在等待事件处，回收闲置生成实例。此时调色实例的借用数仍为 2，生成器的队列与管线各保留一张在途票据。放行后核对两幅画面及最后的清理结果。零预算另用空用户验证。在正式示例上用 `stats=true` 避开投影结果缓存，用 `runtime.resources` 检查借用、复用和预算。用 `runtime.trim` 释放闲置实例，复看旧帧，再重新计算。修改来源、叠加调色、改变画幅、从 NanoUI 的 CUT 页提交参数，再用 MCP 重开。每组像素都与独立整数公式比较。

`metal-chain.json` 分列原生直调、插件和 MCP 耗时。插件计时从生产者进入平台桥接到播放器桥接返回，包含起始标记写入。每轮先回收再重建，紧接着复用相同实例，首次预热后各量 25 次。此时驱动可能已缓存编译结果。MCP 往返另含观察统计、编码、标准输入输出和客户端读取。首次正式观察单列。还会记录进程常驻内存和系统物理计费。

[直接交付纹理的测试](../../tests/system/delivery/metal_stage.py)另用临时播放器，在首次读回像素前清空闲置实例，复核私有和共享纹理仍可读取。示例自身的监看器通过 CPU 终端交付。未覆盖跨设备、HDR、完整导出链、驱动故障或持续实时帧率。
