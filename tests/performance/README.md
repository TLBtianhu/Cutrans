# 视图与播放计时

在仓库根按 [AGENTS.md](../../AGENTS.md) 登记任务。以下 `$TASK` 表示任务名，`d="out/releases/Cutrans 0.49 · 构建 116"` 指向同一批 SDK、应用和插件。签名交付、安装与交互检查见[复验入口](../integration/README.md)。

## 公共函数调用

先关闭其他编译和高负载自动化。用相同的 MCP 请求，分别测构建 113 的手动绑定、本版手动绑定和本版[类型化声明](../../sdk/docs/Calls.md)。每组各启动三个进程，轮换顺序，每个进程都从空用户安装。先核对数值和实例的归属、创建、命中及归还，再比较耗时。

```sh
previous="out/releases/Cutrans 0.48 · 构建 113"
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/packages/typed_calls.py --release "$d" --baseline "$previous"
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/performance/call_scope.py --release "$d" --baseline "$previous" --rounds 301
```

[三层调用](../system/performance/call_scope.py)只由中间库声明底层包。安装、创建合成、准备代码和第一次取样依次记录新增的机器码镜像。准备时不传 `request`。动态依赖要到实际调用时才装入，所以还要单独看第一次取样。每种配置用三个新进程核对这两项，报告中位数。

稳态取样每次先动态获取一次中间库，随后进入联合编译的底层函数 1 次或 128 次，每次借还查表实例。另做一组相同的 128 次查询，每查一次都重新绑定动态入口。两者耗时的差值除以 127，就是多做一次绑定的估算耗时。每组轮换顺序，前三种请求各排除开头五次。报告写入 `proof/call-scope.json`，列出中位数和第 90 百分位，单位毫秒。一次完整取样的时间包含 MCP 通信和客户端处理。

[联合编译检查](../system/packages/typed_calls.py)在 Apple 芯片 Mac 上用两个调用方计算同一组输入。提供者先读取本包附件，再做乘法和加法。检查签名进程实际生成的动态库。通过动态查找时，上层代码按名称请求两个符号。联合优化后，上层的 `ct_render` 应含附件名、乘法和加法指令。两条路径的每个结果都与独立计算比较。原始指令和镜像摘要保存在 `proof/typed-calls.json`。

## 资源查询

先运行[资源窗口与 MCP 交叉验收](../system/desktop/runtime_resources.py)，确认同一进程里摘要与明细的计量一致，筛选只影响所见的行。随后关闭其他编译和高负载自动化，用[同一份查表插件](../system/performance/resource_queries.py)分别打包并测试。旧版只测完整报告和实际查表。新版另测摘要、按包取前 8 项及按号码直查一项。第三组在每次借用时报告原生池读数，用来区分插件上报和查询明细的开销。

```sh
previous="out/releases/Cutrans 0.48 · 构建 113"
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/desktop/runtime_resources.py --release "$d"
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/performance/resource_queries.py --baseline "$previous" --release "$d" --rounds 101 --cycles 4
```

每组分别保留 0、1、64 和 256 个实例。三组轮换全部六种运行顺序，每轮换一次都用新进程。计时包含 MCP 往返和客户端解析，排除构造、安装、每项最初的七次预备请求及内容校验。`proof/resource-queries.json` 的 `summary` 给出微秒中位数和第 90 百分位。`compactBodyBytes` 只计紧凑 JSON 内容，未计协议封装。

## 构建 113 和 116 的短试听

两版分别使用自己的签名程序、SDK、插件和空用户，输入为相同的两份单声道 WAV。计时期间暂停其他编译、批量截图和音频测试。按下列顺序逐条运行，即使某个窗口未达标，也要留下该次报告并继续其余试验。所有声音在设备回调中计量后静音，未测扬声器延迟。

```sh
previous="out/releases/Cutrans 0.48 · 构建 113"
d="out/releases/Cutrans 0.49 · 构建 116"
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/playback/first_block.py --reference "$previous" --release "$d" --desktop --prepared --rounds 4
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/playback/device_wake.py --release "$previous" --wake immediate
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/playback/device_wake.py --release "$d" --wake immediate
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/playback/device_wake.py --release "$d" --wake immediate
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/playback/device_wake.py --release "$previous" --wake immediate
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/playback/device_reuse.py --release "$d" --case all --rounds 3 --idle-seconds 40
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/playback/audition.py --release "$d" --idle-seconds 40
```

1. [首块](../system/playback/first_block.py)交错四轮，不另留设备空闲间隔。离线 MCP 每次取 3,072 帧，核对双声道 PCM，再分列首次、同进程重复、重开进程三种往返耗时。探针与出厂包分开计。116 另测提前准备后的前台等待和含准备的总耗时。桌面分别记启动至播放请求、请求至首块、请求至本路首个非零样本、启动至本路首个非零样本。中位数取自 `first-block.json`。
2. [空闲后的手动短窗](../system/playback/device_wake.py)按 113、116、116、113 运行四次。每次先空闲至少 40 秒，再启动桌面立即按空格，脚本运行 0.3 秒再按空格暂停。保留所有 `device-desktop-immediate-*.json`。设备启动耗时从设备请求起算，本路首块、首个非零样本和停止从播放请求起算。实际按键间隔受界面调度影响。要求设备消费超过 2,400 帧（48 kHz 下的 50 ms），无缺帧、无欠载且校验和相同。暂停前没有回调算未通过，延迟保留为空。40 秒的间隔不能证明硬件已休眠。
3. [完整设备验收](../system/playback/device_reuse.py)保留原脚本，前三轮各含 0.3 秒和 0.9 秒窗口，首个短窗与长窗分别先空闲 40 秒。最后另测同进程再播。用 `device-all-current-*.json` 查设备复用、最后一人退出后的关闭和并行负载。与上一步的独立短窗分列。
4. [定长试听](../system/playback/audition.py)只测 116。先空闲 40 秒，打开桌面点试听，由本路实际消费满 14,400 帧自动结束。再核对 1.25 秒起的 3,073 帧、GUI 与 MCP 取消、静音和三路同播。保留 `audition.json` 与截图。定长试听允许等待首块或设备，不能拿这组结果替代手动短窗。

复核后台取消时另跑 [cancel_instance.py](../system/playback/cancel_instance.py)，把停止命令耗时和实例构造或排队退出的耗时分开看。复验步骤和设备计量字段见[设备验收](../system/playback/device.md)。

```sh
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/playback/cancel_instance.py --release "$d"
```

## 候选列表、真实发声和识别

同一万行数据，每两行重名。分别通过本地数组和跨合成成员查询。核对来源键、消歧后的文字和顺序，计时包括 MCP 往返与完整解析。桌面已打开菜单后的依赖复用另见[功能测试](../system/editing/menu_refresh.py)，该测试包含交互等待，不用于推导响应时间。

```sh
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/performance/choice_labels.py "$previous" "$d" --count 10000 --rounds 16
```

[语音交错测试](../system/resources/voice_paired.py)需要两版都可用的本地权重，模型本身不进入源码仓库。两版分别使用自己的发声参数写法。为旧版提供同一模型与录音的动作参数、安装包列表和资源格式包，详见脚本开头的 `--baseline-input` 说明。在两个常驻进程中逐次校验实际音频和识别的逐字时间，区分首次执行、回收实例后重建与复用。任务用时从提交到采纳完成，包含状态轮询。进程物理计费包括底层库与临时分配，不等同于实例持有的字节。

将 `$MODELS` 指向含 `speech/` 子目录的本地模型附件目录。两版均用 Turbo 和同一个 AISHELL-3 音色生成「大家好，欢迎来到海边。」，核对从零开始的 288,000 帧音频，再对这 6 秒音频做中文识别。

```sh
previous="out/releases/Cutrans 0.48 · 构建 113"
d="out/releases/Cutrans 0.49 · 构建 116"
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/resources/voice_paired.py \
  --baseline "$previous" --release "$d" --models "$MODELS" \
  --baseline-input '{"assets":"ct.speech","packages":["ct.mlx","ct.speech","ct.speech.samples","ct.tts"],"args":{"segment":"one","model":"ct.speech.models/turbo","sample":"ct.speech.samples/aishell3_0011","adapter":""}}'
```

每版各测一次首次执行和紧接着的首次复用，再交错测 4 轮重建与复用，每轮交换两版的先后顺序。`proof/voice-paired.json` 单列首次数据，后 4 轮分别取中位数。`readyMs` 从发起任务算到结果就绪，`jobMs` 从发起任务算到采纳完成，单位均为毫秒。安装、回收和结果校验在计时之外。需要等其他任务退出时可追加 `--wait`，待两个进程就绪后输入 `go` 再计时。

## 从构建 110 到 113

以下对照各用自己的签名应用、SDK 和空白用户。先关闭其他编译和高负载自动化。计时取稳态中位数和第 90 百分位，后者表示九成样本不超过这个耗时。两版都要核对内容和实际运行的工作量。

```sh
previous="out/releases/Cutrans 0.47 · 构建 110"
d="out/releases/Cutrans 0.48 · 构建 113"
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/performance/forwarding.py --baseline "$previous" --release "$d" --rounds 51
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/performance/choice_labels.py "$previous" "$d" --count 10000 --rounds 16
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/performance/prepare_cost.py --baseline "$previous" --release "$d" --rounds 12
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/performance/review.py --baseline "$previous" --release "$d" --rounds 40
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/playback/first_block.py --reference "$previous" --reference-probe "$clock" --release "$d" --desktop --prepared
```

[局部编辑](../system/performance/forwarding.py)在两版里都用同一笔事务插入处理。逐项核对原画、位移、改色和新增图层的结果。比较某次观察的开销时要说明交付分辨率。这里是 160 × 90 的 RGBA，不含 PNG 编码。详细记录见构建 113。

[首块计时](../system/playback/device.md)里的 `clock` 指向用参考版 SDK 编译的 `test.decode.clock.cti`。探针和出厂插件各用单独的新用户。还要比较两版从启动桌面到首个非零样本的总时间。另用当前版的空白用户提前准备同样的取样请求，分别计入准备成本和正式请求的等待。

[预演复核](../system/performance/review.py)用相同的 Zig 插件源码，各自按本版 SDK 打包。两版都测只验结构、试改并计算摘要、分别请求当前与试改内容。新版再测同一笔补丁交付两侧内容，以及插入新合成后对照下游结果。每组预热三次后交错运行，取 640 × 360 画面和 48 kHz 的 4096 帧音频。计时包含 MCP 编码和客户端解析，另行核对投影摘要、PNG 和 WAV 字节并归还帧。

## 历史对照 · 构建 109 和 110

这一节的 d 指向 `out/releases/Cutrans 0.47 · 构建 110`。

只使用两套独立的签名应用、SDK 和本地二进制插件。两版分别构造相同输入，不导入旧作品。计时期间暂停其他编译、桌面批量截图和设备基准。

```sh
old="out/releases/Cutrans 0.46 · 构建 109"
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/performance/forwarding.py --baseline "$old" --release "$d" --rounds 51
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/performance/export_modes.py --baseline "$old" --release "$d"
```

[局部处理](../system/performance/forwarding.py)按两个顺序交替启动独立进程，各启动三次。每个常规项目先预热三次。比较同一处的取样、字段读取、128 个成员下的编辑和多层目录查询。插入图层调整和建立木偶部件解决同一个创作要求，两种做法的操作数与语义不同。核对发生预期差异之前的全部像素。新增层后再分别验证两处是否读到橙色。

[交付计时](../system/performance/export_modes.py)把两个版本的生成素材再导出与新版直接交付作六种排列。每次新进程，从提交后台任务到文件就位且环境已保存。用 FFmpeg 解码全片核对音画摘要。另列同一版本的文件摘要、环境文件字节数和进程物理计费峰值增量。

## 历史对照 · 构建 107 和 109

[同一段音画的对照脚本](compare_instances.py)要求本机仍有两套独立的发行目录和对应作品。两个版本各自运行，均不解析另一个版本的文件。只在本机 Apple Silicon 的 macOS 环境实测。每个进程使用空白临时用户，安装对应服务后导入作品两份。

```sh
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/performance/compare_instances.py \
  --old "out/releases/Cutrans 0.45 · 构建 107" --new "out/releases/Cutrans 0.46 · 构建 109" \
  --old-work "out/works/急性恋愛中毒 · 构建 107/作品环境" \
  --new-work "out/works/急性恋愛中毒 · 构建 109/作品环境"
```

三种配置为 107、109 禁用运行实例、109 默认预算。三者的六种排列各做一轮。每次取全片第 36 秒，分开统计首次、另一个空间首次、两个空间交替和关闭后重开。重开用同一进程。计时只包围 MCP 的 observe，包含编解码与传递，另行开空间和客户端校验不计入。开启 stats，并要求 1、6、8 号合成都经历求值。180 次返回的画面像素和音频字节摘要必须分别一致。同组中 109 的两项用来判断复用本身的影响，和 107 比较会同时包括其他版本变化。

结果写入任务的 `proof/compare-instances.json`。内存单列进程常驻集、系统物理计费及峰值。测试用 `proc_pid_rusage` 读取真实进程，包含底层库和运行时的内存。用 [设备复验](../system/playback/device.md) 另测首块和回调，这里的请求不打开音频输出设备。

## 视图读写、恢复与翻页

[view_state.py](view_state.py) 以两条连接操作同一签名进程。用 `--release "$d"` 生成 states.json，复测时另传 `--baseline 上次的报告路径`，脚本会比对内容、像素、修订及采样条件。对同一批 12,288 个图内对象用 [target_pages.py](../system/delivery/target_pages.py) 的 `--release "$d" --label run` 分别复核完整翻页、筛选及精简字段。基线脚本只用于测量历史程序，不进入应用。计时与并发编译分开做。

[deep_views.py](deep_views.py) 测 1、4、16 份 15 层视图。每种各换 4 个进程，核对修改第一份时其他文件没有重写。[entry_counts.py](entry_counts.py) 测同一文件含 1、16、100、1000 个现场时的读写、刷新与跨环境迁移。两项使用不同的临时用户，报告分别为 `deep-views.json` 和 `entry-counts.json`。

在没有其他编译或批量截图的时段依次运行以下命令。比较构建 102 和 103 时，两版各用自己的签名程序、协议和临时用户，三对交错测量。图内目标以实际画布大小和目录摘要对齐。两版都用 [view_files.py](view_files.py) 计量视图文件操作。对照结果写入本任务的 `proof/comparison.json`。

```sh
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/performance/deep_views.py --release "$d"
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/performance/entry_counts.py --release "$d"
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/performance/compare_views.py "out/Cutrans 0.42 · 构建 102" "out/releases/Cutrans 0.43 · 构建 103"
```

## 4K 播放

[播放计时](frame_timing.py)用本批程序和构建 89 保留的同一段素材做对照。需要本机已有的 `.local/task-records/movie89/proof/timing89.json`，也可用 `--reference` 指定原报告。在托管任务内运行以下命令，先核对窗口尺寸、版本、素材、帧摘要和音频缺样，再解释耗时。离屏窗口、原生窗口、固定时刻驱动和设备回调分别计时。

```sh
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/performance/frame_timing.py --full --rounds 3
```

[界面操作](desktop_comparison.py)、[冷开热开](startup.py)和[前台播放](foreground.py)固定比较构建 89 和 90，仍用当时的程序、输入和基准。保留的旧报告沿用原文件名。这些结果只用于那两个版本之间的比较。

## 播放启动与播放连续性

工作区的空格键测试在真实事件循环中播放 0.3 秒再停。这个参数不包括每次绘制、输入处理和取样的全部开销。要看实际首次回调时间，使用同一份签名应用执行以下命令。先停掉其他编译和密集截图。

```sh
app="$PWD/$d/Cutrans 0.49.app/Contents/MacOS"
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/desktop/workspace.py \
    "$app/cutrans" "$app/cutrans-headless" "$PWD/$d/Runtime/libcutrans-llvm.dylib" "$PWD/$d/Plugins" --measure-startup
```

`workspace/playback.json` 是原始短窗口的断言输入。附加试验每次重开桌面，交错使用 0.3 和 0.9 秒，记录在 `workspace/startup.json`。比较 `audio.first_callback_ns`、`audio.blocks`、播放位置与回调次数。首个值为 null 时，测试停止前还没有回调，不能将这次延迟记作零。持续播放期间的缺帧单独看[主线程阻塞](../system/playback/stall.py)。

**判断时区分设备是否已有使用者。** 在空闲的托管任务用 `--idle-seconds 40` 替换 `--measure-startup`，留存首次短窗、紧接着的长窗，以及两组间隔 40 秒的长窗和紧随其后的短窗。每次都重启桌面。已停止的试次中，设备启动调用的返回时间可能仍为空。取样时钟没有推进时，不能报告已听到声音。

用另一个已登记的任务运行下列对照。它会先启动独立的静音测试流，确认设备实际收到测试信号，再运行原样的 `accept` 测试。结果写入该任务的 `active-output.json`。对照记录只适用于设备正在供声时的启动，不得用来替代普通启动验收。

```sh
python3 -B tools/dev_task.py run "$ACTIVE_TASK" -- python3 -B tests/performance/active_output.py
```
