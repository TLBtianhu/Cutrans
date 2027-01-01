# 周期扩散场的独立接入

先写好 [field.zig](field.zig) 与 [standalone.zig](standalone.zig)，运行 [freeze.py](freeze.py) 后才读取发行 SDK。原算法用种子生成 256 × 256 个 16 位整数，做 32 轮扩散，保留只读结果，再求指定坐标周围 65 × 65 的和。横纵坐标各自循环。改坐标可以复用同一份场，改种子要取另一份。

复验用 macOS、Zig 0.17.1 和一套冻结发行目录。先从仓库根给新任务登记，下列命令中的 `d` 是该发行目录的绝对路径。

```sh
python3 -B tools/dev_task.py start kernel-recheck
python3 -B tools/dev_task.py run kernel-recheck -- python3 -B tests/authors/pools/kernel/freeze.py
python3 -B tools/dev_task.py run kernel-recheck -- python3 -B tests/authors/pools/kernel/verify.py --release "$d"
```

[freeze.py](freeze.py) 在任务的 proof 目录新建 baseline.json，已有基线时拒绝覆盖。[verify.py](verify.py) 先核对源码摘要，再用公开 SDK 打包，空用户安装 GUI、MCP 服务和本包。报告 report.json 包含签名程序摘要、代码行数、8 组逐点校验、实例字节、进程常驻内存、清理及零预算结果。桌面用签名程序的离屏窗口，按 CUT 提交后退出进程，再用深色主题重开。核对 edit-value.png 和 reopen-value.png 中种子 913、坐标 (137, 128) 的结果均为 137417554，另用新的 MCP 进程读取已保存值。

原内核和命令行程序均无需改动。适配时遇到两处容易误读的地方。

- `ct.Pool` 要求构造、析构接收 `*ct.Memory`。原内核接收普通分配器，所以在 [plugin.zig](plugin.zig) 的 Cached 做一次转换。池还给控制对象分配了 8 B，实际保留 131080 B。构造期间同时有一个 131072 B 工作区，单实例峰值 262152 B。预算设为零时直接使用调用分配器，工作区和结果合计峰值 262144 B。
- 清理实例后，再观察相同输入仍可能命中投影缓存。实测普通观察没有新增借用。用 `stats:true` 确认渲染次数为 1，再检查申请、命中、创建的增量，才能验证重建。

每个种子取 11 次中位数。独立版和插件内的冷耗时都含建场和首点，插件还含借用。热耗时按一次借用中连续采样 1024 点的总时长除以 1024。另测热借用加首点、强制求值的 MCP 客户端往返。首次观察单列，包含首次加载等开销。诊断服务使用 macOS 单调时钟，计时数据不进入投影。测量分批执行，机器负载会影响小差异。此例只覆盖同步只读算法，未测并发写入、实时设备或跨平台性能。
