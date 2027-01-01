# 两个插件共用 ct.mlx

这是 Apple 芯片 Mac 上的独立作者复验。首版只依据冻结 SDK 的 docs/Instances.md、示例与公开调用表编写，摘要保存在 first-pass.sha256。对接同批二进制后，仅改了 mlx.zig 的诊断字符串结尾。Zig 0.17.1 缺少 std.fmt.bufPrintZ，改用 bufPrint 并显式补零。实际参与打包的源码和包的摘要见运行记录 shared.json。

两个插件分别声明 requires 和 link 指向 ct.mlx。各自编译 mlx.zig 的调用封装，运行时通过同一份库的公开函数借用和归还。没有引用宿主或提供者源码。SDK 的 pack.py 用 Plugins/ct.mlx.cti 检查链接，安装时用 Packages/ct.mlx 下带原生库与设备附件的完整目录。两者用途不同。安装前只需准备同一批 SDK、应用、Plugins 与 Packages。

在仓库根用已登记且未回收的托管任务执行，替换下面的任务名与发行目录。

```sh
python3 -B tools/dev_task.py run "$task" -- python3 -B tests/authors/shared_mlx/verify.py "$release"
```

脚本只向临时用户安装、强制卸载和重装，不使用开发用户。它取一份发行目录中的唯一 ct.mlx 版本。临时用户和自编 CTI 在退出时回收，精简结果 shared.json 和三张桌面截图写入任务证明目录。检查 success 为 true。

## 如何核算

- **lab.rms** 交替生成高、低电平。信号与自身做点积，除以采样数后开方。默认高电平 0.75、低电平 −0.25，故有效值为 √(5/16)，约 0.559017。绿色条占画面宽度的相同比例。
- **lab.phase** 生成等长的正负方波与循环延时副本。两个信号的点积除以采样数即为相关度。在一个半周期范围内，延时为 d 个采样、半周期为 n 个采样时，相关度为 1 − 2d/n。默认 n 为 65536。延时分别为 16384、32768、49152 时，结果依次为 0.5、0、−0.5。橙色条把 −1 至 1 映射到空到满。

请求的 pairs 指半个方波周期的采样数，也是有效值测试中高低电平的对数。passes 控制点积次数，默认一次。设为多个时每次点积前检查取消。probe 仅为验收故障路径，设为 true 后借用期间读点积前后的原生占用，故意用 PluginFailed 返回这四个字节读数。它不把设备占用写进作品或正常投影。

## 证据怎么读

- 观察用 stats=true 跳过跨请求投影缓存，并核对实际渲染次数。ms 记同步 MCP 调用往返毫秒数。coldRms 为第一次使用库，coldPhase 是第二个插件首次调用，此时库已热。warm 和 zero 是各九次交错计算的中位数，前者按默认预算，后者将 CUTRANS_INSTANCE_BYTES 设为 0。重建时间另列。数字包含进程通信、参数检查和计算。多任务运行中的结果仅供量级参考。
- both、afterClose、afterAUninstalled 分别核对两包共用、关闭一个空间及卸载一个消费者后的命中。nativeBeforeClose、nativeAfterClose 和 nativeAfterWarning 展示原生空闲缓存。实例表中的 unknownCount 表示有外部用量未知，shrunkBytes 为零时仍需通过库读数核对实际收缩。pressure.processBytes 是整个进程的系统物理计费。
- 无窗口运行时连接三个独立 MCP 客户端。warningBusy 在一次借用中请求收缩，plainBusy 和 criticalBusy 在同一实例两次借用时请求销毁。随后一个插件完成，另一插件的旧观察被同一视图的新需求取代。检查 Superseded、leases 及 scratch.bytes。手动请求只测单次回收，没有模拟持续的系统压力。
- 空间打开时，计算中和归还后均拒绝强卸提供者。关闭全部空间，磁盘仍有依赖时，先核对普通卸载被拒，再强卸并在同一进程重装。检查实例消失和冷建后输出恢复。
- 离屏运行签名桌面。浅色窗口中通过 CUT 页改延时，退出后用 MCP 打开复算。关闭所有进程，再直接改临时环境的 Compositions/1.cut，保留 environment.json。深色窗口重开，再用 MCP 确认修订号和结果。三张截图供核对两种色条和数值。
