# 独立作者专项测试

[资源池与并发](pools/README.md)包含提供者替换、四路扩容、图层保活和独立内核接入。首次盲开发与修订版复验分开记录。

这些包只用[公开 SDK](../../sdk/README.md)。从仓库根目录调用下表中的脚本。脚本会在临时目录内打包，并创建独立用户和测试环境。更多可单独试用的插件见[示例索引](../../examples/README.md)。

| 测试场景 | 脚本与检查点 |
| --- | --- |
| [温室中两个同名花坛](shared_selection/README.md) | [MCP](shared_selection/check.py) 和 [桌面](shared_selection/Desktop.md) 核对主选择、换序与撤销。切换花坛时，旧植株不能自动交给同键的新植株。 |
| [游标尺的指针回执](pointer_receipt/README.md) | [probe.py](pointer_receipt/probe.py) 核对预览、取消和提交。只有显式请求本步的逻辑值，回包才包含完整草稿。 |
| [礼堂座位图](target_directory/README.md) | [check.py](target_directory/check.py) 在同一帧分页找座位，核对裁片、缩放和按键命中。 |
| [不同引用路线进入同一合成](view_entries/) | [entries.py](../system/views/entries.py) 核对每条路线进入的现场、改指、重排和返回。 |
| [绘图区与原生标尺](plot_geometry/README.md) | [geometry.py](../system/views/geometry.py) 比较线性和反向对数轴上同一点的读数。 |

下面的 `task` 是[已经登记](../../docs/开发任务与构建回收.md)的任务名。前三组脚本用发行目录作位置参数，后两组用 `--release`。

```sh
d="$PWD/out/releases/Cutrans 0.46 · 构建 109"
python3 -B tools/dev_task.py run "$task" -- python3 -B tests/authors/target_directory/check.py "$d"
python3 -B tools/dev_task.py run "$task" -- python3 -B tests/system/views/entries.py --release "$d"
```
