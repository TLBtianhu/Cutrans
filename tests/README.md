# 测试导航

先看自己需要证明什么。构建成功只能说明入口能启动。交付时还要检查空用户、包的来源、编辑结果和进程退出后的状态。以下命令从仓库根执行，`TASK` 表示已按[开发任务说明](../docs/开发任务与构建回收.md)登记的任务名。

## 常用入口

| 要验证的事 | 测试入口 |
| --- | --- |
| 迁移后 Zig 字面量路径、入口文档、SDK 生成结果及插件索引 | [源码布局](tooling/source_layout.py)，本机交付齐全时可加 `--delivery` |
| 当前发行的应用、SDK、归档、仓库与离线包是否一致 | [release_layout.py](release_layout.py)，加 `--compare-sources` 核对当前源码 |
| 不提供宿主源码、开发工具链或旧缓存，能否离线加载插件 | [隔离工具](isolation)与[冻结宿主复验](system/frozen.py) |
| 宿主读写、手势和 NanoUI 的基本行为 | [宿主单元测试入口](../src/host/test.zig)与[基础验收](system/accept.py) |
| 签名桌面、MCP、音画和设备回调 | [联合回归](system/regression.py)，含[界面阻塞时播放](system/playback/stall.py) |
| [出厂包](../docs/插件索引.md)的合成、编辑器、播放器和主题 | [出厂矩阵](system/packages/factory_matrix.py)与[只加载计算依赖](system/evaluation/compute.py) |
| 作者工具、构建回收和目录隔离 | [工具测试](tooling)与[目录隔离](tooling/layout_isolation.py) |
| 多目标位码、原生桥接和独立作者 | [包测试](integration/packages) · [跨平台](integration/cross/README.md) · [独立样例](authors) |
| 启动耗时、视图保存、取帧成本 | [性能测试](performance/README.md)，正式签名程序和独立测试程序分别计量 |

刚完成首次交付并同步作者产物、模拟源和模拟用户时，可用 `python3 -B tests/release_layout.py --compare-initial` 比对这一刻的完整快照。日常发布或更新后，三处允许有差异，核对发行目录只需默认命令。

签名发行使用下面前三条命令。插件有新改动时，改用最后一条命令，选择另一个已登记的任务名 `PLUGIN_TASK`。它会用冻结 SDK 临时编译当前插件源码。首页的离线安装仍核对原发行包。

```sh
python3 -B tests/release_layout.py
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/frozen.py
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/regression.py
python3 -B tools/dev_task.py run "$PLUGIN_TASK" -- python3 -B tests/system/regression.py --current-plugins
```

若某项失败，在相同输入和同一任务中重跑该项。例如在原命令末尾加 `identity`，只重跑桌面身份检查。先查任务的 `proof/regression.json`，再看 `proof/joint-check.json`。后者在所有回归项通过前会标为未完成。

## 安装与断网重开

```sh
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/distribution/eq_flow.py
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/distribution/ui_install.py
```

[EQ 更新](distribution/eq_flow.py)从独立作者目录编译，修改源码后再次发布，检查下载请求、收据、断网重开和声音。[桌面安装](distribution/ui_install.py)从空用户进入 NanoUI，检查安装和再次打开。两个脚本默认选当前交付，传 `--dir` 可显式指定。要验证多包更新，给[更新测试](distribution/plugin_update.py)传入 `--baseline-repo`，使用同一 ABI、尚未更新目标包的来源。

## 按编辑问题找专项

- 作品改错行，先查[对象选择](system/editing/focus.py)和[手势并发](system/editing/gesture_race.py)。只改取景却影响作品，查[视图与绑定](system/views)及[作品环境](system/environment)。
- 进入引用后时间错位，查[多层往返](system/navigation/navigation_matrix.py)。切换中写到了旧目标，查[定位中切换](system/navigation/switch_target.py)。点击和实际位置有偏差，查[绘图区](system/views/geometry.py)及[播放尺](system/playback/playback_range.py)。
- 检查 GUI、MCP 和文本交接，按[复验说明](integration/README.md)跑桌面、视图文件和重开。拿现成作品复核时，先看[作品专项](system/works)的输入与输出目录，只在临时副本上编辑。

[系统旧验收记录](system/receipts)和[历次集成核对脚本](integration/receipts)只用于追溯当时的测试条件。本版使用上述入口。收尾时按[任务规则](../AGENTS.md)留下必要证据，回收临时用户、编译缓存和原始回包。
