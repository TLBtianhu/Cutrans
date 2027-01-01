# 用独立插件复验运行实例

三组案例使用 [0.49 公开 SDK](../../../sdk/docs/Instances.md) 的 ABI 49。先看单个算例的输出和分配，再看不同连接、版本及窗口是否共用同一份实例。

| 算例 | 要确认的行为 |
| --- | --- |
| [积分表](shared/README.md) | 两个消费者同时读一张表，换提供包或底层算法库后只回收卸载的版本 |
| [涟漪](exclusive/README.md) | 并行写入各自的工作区，预算满时临时分配，最后归还 |
| [测站](catalog/README.md) | 按内容、资源和附件版本查表，计数溢出时释放半成品并直接扫描 |

在仓库根目录执行。`task` 是已登记的托管任务名，`d` 是同一批 SDK、应用和 Plugins 的发行目录。第一项只需 SDK，冻结前也能用 `--sdk sdk` 独立运行。其余三项使用 macOS 签名应用与已编译的入口服务，每项都从空用户开始。

```sh
python3 -B tools/dev_task.py run "$task" -- python3 -B tests/authors/instances/check_sdk.py --sdk "$d/SDK"
python3 -B tools/dev_task.py run "$task" -- python3 -B tests/authors/instances/shared/verify.py --release "$d"
python3 -B tools/dev_task.py run "$task" -- python3 -B tests/authors/instances/exclusive/check.py --release "$d"
python3 -B tools/dev_task.py run "$task" -- python3 -B tests/authors/instances/catalog/replay.py --release "$d"
```

[独立验证](check_sdk.py) 用 `pack.py` 打包并检查 8 个包和 3 份换版，再用 `mock.py` 核对 13 组输入。模拟器的 `--memory-budget` 按字节设定可保留的实例总量。积分表按刚够、差 1 字节、零预算三档比较。涟漪分开检查正常借用、私有工作区、分配后失败和零预算。测站检验单项计数 65,535 和 65,536 的分界，以及只够分配控制对象时的回收。成功取样时核对峰值、分配和释放次数、结束后余量。注入构造失败时验证错误内容，实际宿主另查释放和下一次重建。报告存入任务的 `proof/sdk.json`。

签名版用 `CUTRANS_INSTANCE_BYTES` 设置保留预算。先核对 `observe(stats=True)` 的输出和实际渲染次数，再读 [runtime.resources](../../../sdk/docs/Runtime.md#运行时资源)。直接命中投影缓存会跳过插件入口。三个案例的实例都通过分配器取得内存，因此 `bytes` 和 `managedBytes` 应相等。调用内的临时分配另见 `scratch`。系统常驻内存还含代码、缓存等，清空实例后不能据此假设进程会立刻释放相同数量的物理页。

各自的报告在任务 `proof` 下的 `shared/report.json`、`exclusive/report.json` 和 `catalog/report.json`，截图放在相应的报告旁。计时包含 MCP 本地往返，只供核对当次运行。用例没有启动音频播放或 GPU 计算。
