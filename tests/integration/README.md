# 签名宿主和独立插件的复验入口

从仓库根按 [AGENTS.md](../../AGENTS.md) 注册新任务。下列测试把临时用户、缓存和测试包写入托管目录。证据在该任务的 proof 下。已回收的任务只供读记录。[性能对照](../performance/README.md)单独安排。首次编译混合语言包时还需[指定平台的工具链](../../sdk/docs/Platforms.md)。主程序日常执行无需这些开发工具。

## 0.49 的可选实现与短试听

先核对[实现选择](../../sdk/docs/Capabilities.md)和[发声约定](../../sdk/docs/Speech.md)。按[六组独立接入](../authors/README.md)准备互相隔离的作者目录。换算法时留存上层 `ct.tts.cti` 原始字节。运行后要对比采样内容、撤销、重开和实际的包依赖。仅凭模型名称改变无法验收。

```sh
d="out/releases/Cutrans 0.49 · 构建 116"
for test in editing/action_forms editing/menu_refresh desktop/value_readout desktop/diagnostic_detail; do
    python3 -B tools/dev_task.py run "$TASK" -- env CUTRANS_SERVICES="$PWD/$d/Plugins" python3 -B "tests/system/$test.py" || exit 1
done
for test in resources/voice_provider desktop/runtime_resources playback/audition playback/cancel_instance; do
    python3 -B tools/dev_task.py run "$TASK" -- python3 -B "tests/system/$test.py" --release "$d" || exit 1
done
```

第一组声音测试只需出厂插件和本机系统语音。另有本地模型时，把 `MODELS` 指向权重包自己的 `files` 目录。下面两条会临时打包权重、生成声音并在卸载后读回已采纳结果。权重不在源码仓库。

```sh
for test in voice_resources voice_gui; do
    python3 -B tools/dev_task.py run "$TASK" -- python3 -B "tests/system/resources/$test.py" --release "$d" --packages "$d/Packages" --models "$MODELS" || exit 1
done
```

用[定长测试](../system/playback/audition.py)核对实际交付的样本数，包括静音和末尾不足一块的情况。用[停播测试](../system/playback/cancel_instance.py)检查未出声时的取消是否到达构造函数、第二人能否接手。按墙钟播放 0.3 秒后暂停另用[设备复用测试](../system/playback/device_reuse.py)，避免把设备准备时间计入已交付的内容。

## 构建 116 的调用、实例和准备

前一轮的[六组复验](packages/author_suite.py)仍可单独运行。下面的每一条测试命令都使用临时用户。计时请分开运行，避免争用音频设备或本机编译器。

```sh
d="out/releases/Cutrans 0.49 · 构建 116"
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/integration/packages/kit.py
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/packages/backend_replace.py --release "$d"
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/desktop/script_sync.py
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/evaluation/preparation.py --release "$d" --gui
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/evaluation/instance_handoff.py --release "$d"
python3 -B tools/dev_task.py run "$TASK" -- env CUTRANS_SERVICES="$PWD/$d/Plugins" python3 -B tests/system/environment/diagnostics.py
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/delivery/decode_instances.py --release "$d"
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/authors/editor_handoff/verify.py "$d"
```

[替换测试](../system/packages/backend_replace.py)分别换底层代码和附件，比较上层 CTI、作品字节、机器码缓存、真实输出以及重启后的实例。另测一字节预算差和普通构造错误。多操作者交接时用 `sync` 与 `automation.Pause`，核实实际修订和计算结果。

## 构建 116 的来源、事务与文件交付

在独立任务中使用当前的签名目录。下列测试分别覆盖联合改动、离线修改、换源后的导航、局部处理、实际图形交互和五种文件。全量回归也会检查目录和取样影响。另见[六组作者测试](../authors/README.md)和[性能对照](../performance/README.md)。

```sh
d="out/releases/Cutrans 0.49 · 构建 116"
exe="$d/Cutrans 0.49.app/Contents/MacOS/cutrans-headless"
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/environment/member_origins.py "$exe" "$d/Runtime/libcutrans-llvm.dylib"
for script in editing/transactions navigation/forwarded evaluation/local_effects; do
    python3 -B tools/dev_task.py run "$TASK" -- python3 -B "tests/system/$script.py" --release "$d" || exit 1
done
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/desktop/insert_plugin.py
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/desktop/review_content.py
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/desktop/value_readout.py
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/editing/menu_refresh.py
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/resources/resource_choices.py "$d/Cutrans 0.49.app/Contents/MacOS/cutrans" "$exe" "$d/Runtime/libcutrans-llvm.dylib"
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/desktop/output_framing.py
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/delivery/output_files.py --release "$d" --large
```

展开[长结果](../system/desktop/value_readout.py)后先翻到末尾，保持结果编号，再由另一条连接改动取样内容。桌面应跟随新内容刷新，原连接用 `value.read` 还能把原修订的全文拼回，归还后再读应失败。

[候选菜单](../system/editing/menu_refresh.py)在一万行中筛选同名项。只改另一个合成、同一来源的其他字段或同一行内不参与显示的数值时，`menuReused` 增加。首次打开和改名时，`menuReads` 各增加一次。这两个数字只统计当前检查器对展开菜单的复核与整份查询。脚本交接时间还包括跨进程提交、等待和绘制。另用[资源选择](../system/resources/resource_choices.py)在作品修订不变时停用并重新启用提供包，比较 GUI 和 MCP 的选项及重名标签。

## 多现场、视图与位置

以下 `$d` 指向同批发行目录，当前为 `out/releases/Cutrans 0.49 · 构建 116`。`$TASK` 是已登记的任务名。可以逐项执行下面的脚本，或用这组命令连续检查七项行为。

```sh
d="out/releases/Cutrans 0.49 · 构建 116"
(
    for test in views/entries views/missing views/identity views/geometry views/dynamic views/entry_controls navigation/switch_target; do
        python3 -B tools/dev_task.py run "$TASK" -- python3 -B "tests/system/$test.py" --release "$d" || exit 1
    done
)
```

| 复验入口 | 需要核对的结果 |
| --- | --- |
| [entries.py](../system/views/entries.py) | 从两条路径进入同一来源时使用正确的现场。独立修改、另存与重开后，选中的现场和返回位置仍对应原路径。 |
| [missing.py](../system/views/missing.py) | 停用或卸载提供包后，三层现场里的缺失字段保留，能用的字段仍可编辑。装回后再读原值。 |
| [identity.py](../system/views/identity.py) | 进程退出后改文件名仍能继续编辑。遇到同一身份的多个副本时给出提示，检查不同 profile 的恢复顺序。 |
| [geometry.py](../system/views/geometry.py) | 用实际窗口坐标点绘图区，核对外尺、编辑图和 MCP 读回的位置。 |
| [dynamic.py](../system/views/dynamic.py) | 编辑器在运行中改变呈现方式时，检查绘图区、标尺和指针分派。 |
| [entry_controls.py](../system/views/entry_controls.py) | 在桌面管理现场，核对切换、绑定和再次打开后的实际内容。 |
| [switch_target.py](../system/navigation/switch_target.py) | 单窗、双窗分别在空闲和定位过程中切换合成并立即改值。核对切换后的选中项、落盘的 CUT 和新进程读回的值，确认只修改了新目标。 |

六组独立复验见[多现场示例](../../examples/view_entries/README.md)。[编辑器独立分包示例](../../examples/editor_packages/README.md)覆盖自定义布局、标尺和视图文档。

先运行 [states.py](../system/views/states.py) 和 [timeline_ranges.py](../system/editing/timeline_ranges.py)，分别传 `--release "$d"` 和 `--release "$d" --desktop`。前者用同类型的两个实例验证状态引用和三层返回，后者同时检查公开的七个时间编辑器。再用 [bindings.py](../system/views/bindings.py) 复核并发、手势取消与重开。多层定位用 [navigation_matrix.py](../system/navigation/navigation_matrix.py) 和 [非时间定位](../../examples/navigation/nav/README.md)。不要只对比最后一帧，还要检查途中每一级的引用路径、分支和取景。

以下入口均可传 `--release "$d"`。

- 用 [view_files.py](../system/views/view_files.py) 验证视图文档读写、批次冲突和进程恢复。[trail.py](../system/navigation/trail.py) 检查重开后的引用路径和中途改指。查询多解候选时，应保留原现场及其令牌，选择分支后再检查各层的 `returnEntry`。
- 用 [forwarded.py](../system/navigation/forwarded.py) 验证沿用目录的逐级定位。换掉中间来源后，即使成员键和最终目录都相同，旧手势仍须失效。逐层核对原位返回的目标和深度，重开后检查旧选择已清空、原视图文件未改写。
- 用 [home.py](../system/views/home.py) 检查首页继续编辑、双窗口和文本交接，再用 [presentation.py](../system/views/presentation.py) 核对自定义界面中的呈现和位置。
- 用 [request.py](../system/evaluation/request.py) 核对格式声明的求值字段。用 [compute.py](../system/evaluation/compute.py) 从空用户开始验证纯计算。63 种合成的依赖合计 80 包。需要操作画布时，显式安装对应的编辑器包，例如 `ct.edit.editor` 提供 `ct.edit.editor/timeline`。

## 播放、图内目标与手势

[播放尺交接](../system/playback/playback_range.py) 使用 `--release "$d"`。从空用户安装一个独立音频插件，MCP 设置页面的非整数起点，NanoUI 点波形与播放尺的两端和中间，核对时间、取景、修订和环境文件。再用 [timeline_axes.py](../system/editing/timeline_axes.py) 检查波形与播放游标的位置。

用 [target_cost.py](../system/delivery/target_cost.py) 加 `--release "$d"` 计量单帧和复看。先在同一设备上分别跑待对照的签名构建。核对三个包的摘要、像素摘要和帧释放后计费归零，再比较目录字节和本机请求中位数。这里未编码 PNG。查一条和翻完整份目录的差别见下一个测试的 scope.json。

按需读取目标用 [observations.py](views/observations.py) 和 [target_scope.py](../system/delivery/target_scope.py)，分别带上 `--release "$d"`。前者测试重叠、裁切、并发修改和手势，后者在歌声与字幕中取完所有页并核对原图顺序。使用 [独立作者的座位图](../authors/target_directory/README.md) 时，直接把发行目录作为位置参数。这里只需要取三项，检查编辑、相邻对象与重开。

核对桌面和 MCP 是否命中同一目标时，依次运行这两条命令。查看本任务 `proof/observations.json` 中的裁切、分页和撤销结果，再核对 `proof/signed/layout.json` 以及同目录的深浅色截图。

```sh
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/integration/views/observations.py --release "$d"
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/integration/views/layout.py --release "$d"
```

改手势或对象选择时，先用上面的 target_scope.py，脚本对照局部取景、交付裁切与按键选中，另测桌面长表交接。再用 [cue_grid.py](../system/editing/cue_grid.py) 与 [split_precision.py](../system/editing/split_precision.py) 验证实际按下、移动和松手。前者同样传发行目录，后者再加 `--gui`。只跑按键选择覆盖不到拖动回执的消费路径。

## 核对交付

先核对 SDK、签名和构建输入。只拿到 SDK 的开发者可从[独立说明](../../sdk/Claude.md)开始。运行本仓库的验收时，按下列顺序检查，示例任务名请换成尚未使用的名称。

```sh
python3 -B tools/dev_task.py list
python3 -B tools/dev_task.py space
python3 -B tools/dev_task.py start fresh-check
python3 -B tools/dev_task.py run fresh-check -- python3 -B tools/release/build_release.py --check
python3 -B tools/dev_task.py run fresh-check -- python3 -B tests/system/frozen.py
python3 -B tools/dev_task.py run fresh-check -- python3 -B tests/system/regression.py --current-plugins
```

[离线验收](../system/frozen.py)从发布的 SDK 压缩包与六个独立服务的源码开始。在空用户安装服务后，隔离网络和开发工具，检查首次装入、重开及清空缓存后重编的结果。验收记录为 `frozen.json` 和 `offline.json`。

[系统回归](../system/regression.py)需要支持 libx264 的 ffmpeg。它会运行 [accept.py](../system/accept.py)、签名桌面、双入口、音画采样和设备回调等 13 组验收。`--current-plugins` 使用签名宿主和当时冻结的 SDK，在临时目录从当前源码重编出厂插件。基础测试和音画测试使用新归档，首页「安装出厂包」仍检查原离线快照。复跑单项可以用 `regression.py --current-plugins signals`。只有同一批输入全部通过才生成完整的 `joint-check.json`。

要核对原始发行目录本身，执行 `python3 -B tests/release_layout.py`。只有在要比对打包时的源码时才加 `--compare-sources`。当源码和发行一致时，也可用不带选项的 `regression.py` 验证原始归档与重新打包的音画插件逐字节相同。源码已更新时，这项严格对照会报告差异。要实测更新路径，用托管命令运行 [plugin_update.py](../distribution/plugin_update.py)，需提前编好新版的三个作者包。

若当前发行快照已经包含这三个包的最新内容，给测试指定同一 ABI 下更新前的**仓库**。应用仍用当前签名构建，更新在临时用户和临时仓库副本进行。把 `BASELINE_REPO` 设为这份仓库的路径。

```sh
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/distribution/plugin_update.py --baseline-repo "$BASELINE_REPO"
```

源码中的 `sdk` 存放协议、工具和示例，公共依赖包的源码在 `plugins/src/包名`。发行 SDK 按 `dependencies.json` 把它们带到 `SDK/deps/包名`。测试独立打包时使用 [sdk_fixture.py](../system/sdk_fixture.py) 组装副本。传入已经发布的 SDK 时只复制该目录，缺少依赖就直接报错。

## 分开定位

| 想检查什么 | 测试及范围 |
|---|---|
| 位码和多目标目录 | [可移植条件](packages/portable_sdk.py)、[提取与去重](packages/bundle_sdk.py)、[运行组件](packages/backend.py)、[平台与顺读提示](packages/platforms.py) |
| 出厂包 | [目标矩阵](packages/targets.py)重编并检查依赖，[独立装入](packages/objects.py)在新的进程验证每个库的外部符号 |
| 同一份位码实跑 | [计算库基准](cross/README.md)与 [Linux 无窗口应用](guest/README.md)分别检验运算和完整安装重开 |
| 独立作者 | [independent.py](packages/independent.py)用本批 SDK 重打三组 Zig 示例，逐个比对作者报告与已发布内容 |
| 观察与界面 | [并发与目标坐标](views/observations.py)、[布局](views/layout.py)均可传 `--release "$d"`。个别测试使用 C 接口探针。独立作者与出厂业务入口都用 Zig |
| 像素和显示 | [设备资源](media/gpu.py)验证 Metal 读回、借用与释放。[解码器](media/decode.py)的逐点对照、切片寿命与预算边界见[解码复验](media/Decode.md) |

## 独立作者交付

三组作者各用本批 SDK 和签名程序运行自己的验证脚本。按[双路时差仪](../../examples/zig_plugins/ember/README.md)说明构建并复验两件套。[星环片头](../../examples/zig_plugins/orbit/verify.py)和[夜花图](../../examples/zig_plugins/petal/verify.py)的两个位置参数分别为 `"$d"` 和 `"$d/Plugins"`。将各自的报告分开放置，避免同名的 report.json 互相覆盖。

将下面的三个变量分别指向时差仪、星环片头、夜花图的 report.json。脚本先查宿主、桌面和 SDK 摘要，再比较各包的 CTI 与按平台提取结果。缺一份报告就不能完成这一项。

```sh
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/integration/packages/independent.py \
    --ember "$EMBER" --orbit "$ORBIT" --petal "$PETAL"
```

未交付时只在临时目录重打。显式指定 `--publish` 才会新建交付目录。已有交付时只能逐字节比对。

## 交接与历史记录

[交付核验](verify_delivery.py)复核本批构建和已留存的验收结果。运行核验不会补齐缺少的试验。确认材料完整、进程退出后，由主代理按[任务回收流程](../../AGENTS.md)执行主工程验收。

构建 109 先核对签名应用、SDK 和构建输入。然后分别复查独立重建、安装和分发、GUI 与 MCP、作品、实例性能、压力和收缩、[语音堆占用](../system/resources/voice_heap.py)、[三维与视频](../system/resources/prepare.py)、[观察目标](../system/scheduling/targets.py)及[真实设备回调](../system/playback/device_reuse.py)。实例计量、可达的堆内存和系统物理计费分别保留。堆实验要比较相同 PCM 下的默认值和关闭大块缓存时的结果。设备实验独立检查 0.3 秒短试听、0.9 秒长试听、同进程复播与并行负载。

本机保留各任务记录时，在托管任务内运行 `python3 -B tests/integration/verify_delivery.py`。全部通过才写 `verified.json`。缺证或失败时返回非零，按组列入 `incomplete.json`，记录已读文件的摘要。排查时用 `--only pressure heap device` 等选项，只写 `partial.json` 并列出未查项目。`--help` 列出组名。另一个开发目录应先用 `python3 -B tests/release_layout.py --compare-sources` 检查发行内容，再在自己的临时用户下重跑测试。

107 的设备冷启动专项在本机未通过。[原核验脚本](receipts/proof107.py)和原始记录供追溯。109 读取旧测的输入与负载进行对照，逐份检查本次设备报告，保留历史失败和当前结果的区别。

108 是未交付候选。它的独立 SDK 测试误把 `runtime.trim` 的参数表判成空表，漏掉了可选的 `level`。本机在 `.local/task-records/roll109/proof/候选108复核.md` 保留了原始失败与 109 重测的复核步骤和临时脚本。归档结果单写 `candidate108.json`，始终保留 `verified=false`。

109 另行核对新 SDK 解压后的全部独立测试、[新作者的无时间插件](packages/segments/verify.py)、GUI 与 MCP 的资源计数，以及 107 至 109 之间的包摘要。109 的签名程序与 108 分开验证。保留的 108 资料包括历史对照、独立模型实验和输入未变的单测。核对源码、运行组件和示例包时，任何一项不符都会使对应组失败。

[历史核验脚本](receipts/)保留当时的路径、版本和摘要，只供追溯。构建 106、105、104、103、102、100、99、90 分别对应 [proof106.py](receipts/proof106.py)、[proof105.py](receipts/proof105.py)、[proof104.py](receipts/proof104.py)、[proof103.py](receipts/proof103.py)、[proof42.py](receipts/proof42.py)、[proof41.py](receipts/proof41.py)、[proof40.py](receipts/proof40.py) 和 [proof90.py](receipts/proof90.py)。脚本内容未随目录变更改写，不能用来核验当前版本。


## 视图监听、独显与跟随

[声音](../system/playback/monitoring.py)和[画面](../system/views/visibility.py)都使用两个观察者，另看普通作品输出、下游和导出。在同一构建的托管任务中可按需重跑。使用新的任务名时，回归总表会在所有项目通过后生成。

```sh
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/regression.py --current-plugins monitoring visibility
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/playback/edit_monitor.py --release "$d" --plugins "$d/Plugins"
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/playback/follow.py --release "$d"
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/navigation/follow_path.py --release "$d"
```

[跨合成跟随](../system/playback/follow.py)校对真实窗口、共享控制、采样帧与位置。[引用定位](../system/navigation/follow_path.py)覆盖重复引用、反查多解、并发变更和改指。计时期间避免并行编译和批量截图。

[剪辑屏蔽](../system/playback/edit_monitor.py)单独检查两个视图、下游、GUI 和播放中切换的设备样本。[桌面播放](../system/desktop/workspace.py)加 `--measure-startup` 后交替运行 0.3 秒和 0.9 秒共八次。先核对设备代次与流的 `device_generation`。设备在 `device.requestedNs + device.startedNs` 就绪。将流的 `started_ns` 分别加上 `first_block_ns`、`device_attached_ns`、`first_callback_ns` 和 `stopped_ns` 才能与它比较。若停止前未收到首次回调，保留该条原始记录，另行安排复测。

另用 `--idle-seconds 40` 比较连续启动与间隔启动。它和 `--measure-startup` 互斥。脚本保留第一轮 0.3 秒检查，追加一轮 0.9 秒，再两次等待指定秒数后运行 0.9 秒与 0.3 秒。查看 proof/workspace/idle.json。间隔从上一次桌面进程退出算起，不能据此判定硬件是否休眠。桌面异步停止时只取当时的状态，未记录首次回调的试次不能计为零延迟。
