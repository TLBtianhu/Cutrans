# 独立作者专项测试

## 0.49 的独立接入

构建 114 冻结后，六位作者分别只读公开 SDK，在自己的目录完成源码，再用签名程序和二进制包验证。构建 115 和 116 继续用这批输入，以便核对宿主变化对同一组作品和插件的影响。

| 独立作品 | 验证重点 |
| --- | --- |
| [小词表普通话合成](free_speech/README.md) | 用四个共振峰合成台词，保留已交付的配音 CTI，逐样本比较原生程序与插件 |
| [可选发声资源](voice_options/README.md) | 同名选项、缺失、错误类型、生成后卸载、采纳和重新打开 |
| [织纹生成](choice_domain/README.md) | 在配音以外复用同一选择机制，检查运行中切换算法与旧结果提交 |
| [分层计算库](typed_tree/README.md) | 四层调用，只换附件或只换最底层算法，上层归档不动 |
| [实例明细](instance_pages/README.md) | 两个插件共享资源，跨页查询时收缩、卸载和回收 |
| [首块延迟](delayed_source/README.md) | 预热交接，分别测按墙钟暂停、按样本数播完和停止后是否还在计算 |

在两个独立的托管任务中运行[复验脚本](../integration/packages/selection_suite.py)。第一次生成 `result.json`，第二次可追加 `--baseline` 和第一次报告的绝对路径。脚本核对作者输入、归档和每个场景的验收项。截图和耗时分别记录，不要求每次运行的数值相同。

```sh
d="out/releases/Cutrans 0.49 · 构建 116"
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/integration/packages/selection_suite.py --release "$d"
```

## 0.48 的独立接入

构建 111 冻结后，六位新作者只读公开 SDK 开发。第二位作者拿到第一位作者底层库的公开函数约定，独立写好实现后只接收编译包和附件。各组保留首次运行前的源文件摘要。完整的原始记录和构建 113 补测见交接。

| 独立作品 | 验证重点 |
| --- | --- |
| [八综织机](call_chain/README.md) | 四层动态和联合调用、每层实例、附件和零预算 |
| [反向提综表](alternate_backend/README.md) | 上层 CTI 逐字节一致的情况下，同机两个实现互不干扰 |
| [灰阶标定](pool_lifetime/README.md) | 并发、取消、压力收缩、只卸一个使用者和卸载提供者 |
| [海报位图](external_device/README.md) | 系统位图、未知颜色空间、调用临时区、输出与缓存重叠 |
| [织带裁配](identity_review/README.md) | 重名与改指，GUI、MCP 和直接改 CUT 的实际结果 |
| [印花分区](cold_start/README.md) | 代码与取样预热、实例构造时编辑、撤回准备后前台观察继续 |

重新运行以下命令会在各自的临时用户中重建六组插件，核对桌面与 MCP。复验器先生成二进制交接目录，第二组的脚本只拿这个目录。运行时须使用同一批冻结的应用、SDK 和必需的二进制服务。

```sh
d="out/releases/Cutrans 0.49 · 构建 116"
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/integration/packages/author_suite.py --release "$d"
```

## 构建 110 的独立接入

构建 110 冻结后，各组只按同批公开 SDK 开发。写出首版后再用签名应用和安装用的二进制包联调。每个目录都有复验脚本和实测边界。用独立临时用户运行，在桌面进程完全退出后才能从外部直接修改 CUT。

| 任务 | 最容易漏掉的核对 |
| --- | --- |
| [只调整一处眼睛的高光](layer_filter/README.md) | 遮罩、单层读取、原画新增图层，以及换成另一份含相同键的原画 |
| [在上百轨中调整一条](track_eq/README.md) | 侧链、前瞻量、乱序分块、旁通和上游重排 |
| [用纸张库存估算装订数量](custom_catalog/README.md) | 改了中间来源，最终纸库未变，两处选择仍要分别确认 |
| [灯光的多人交接](editor_handoff/README.md) | 保持桌面 CUT 草稿，两条 MCP 连接换序和改值，再跨环境复制 |
| [两组计算共用设备库](shared_mlx/README.md) | 并发借用、退出一方、内存压力、卸载、零预算和重建 |
| [输出大文件与一组图](stream_output/README.md) | 文件完整性、重名、取消、旧快照、环境素材的采纳和撤销 |

## 其他专项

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
d="$PWD/out/releases/Cutrans 0.49 · 构建 116"
python3 -B tools/dev_task.py run "$task" -- python3 -B tests/authors/target_directory/check.py "$d"
python3 -B tools/dev_task.py run "$task" -- python3 -B tests/system/views/entries.py --release "$d"
```
