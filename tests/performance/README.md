# 视图与播放计时

在仓库根按 [AGENTS.md](../../AGENTS.md) 登记任务。以下 `$TASK` 表示任务名，`d="out/releases/Cutrans 0.46 · 构建 109"` 指向同一批 SDK、应用和插件。签名交付、安装与交互检查见[复验入口](../integration/README.md)。

## 跨构建比较运行实例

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
app="$PWD/$d/Cutrans 0.46.app/Contents/MacOS"
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/desktop/workspace.py \
    "$app/cutrans" "$app/cutrans-headless" "$PWD/$d/Runtime/libcutrans-llvm.dylib" "$PWD/$d/Plugins" --measure-startup
```

`workspace/playback.json` 是原始短窗口的断言输入。附加试验每次重开桌面，交错使用 0.3 和 0.9 秒，记录在 `workspace/startup.json`。比较 `audio.first_callback_ns`、`audio.blocks`、播放位置与回调次数。首个值为 null 时，测试停止前还没有回调，不能将这次延迟记作零。持续播放期间的缺帧单独看[主线程阻塞](../system/playback/stall.py)。

**判断时区分设备是否已有使用者。** 在空闲的托管任务用 `--idle-seconds 40` 替换 `--measure-startup`，留存首次短窗、紧接着的长窗，以及两组间隔 40 秒的长窗和紧随其后的短窗。每次都重启桌面。已停止的试次中，设备启动调用的返回时间可能仍为空。取样时钟没有推进时，不能报告已听到声音。

用另一个已登记的任务运行下列对照。它会先启动独立的静音测试流，确认设备实际收到测试信号，再运行原样的 `accept` 测试。结果写入该任务的 `active-output.json`。对照记录只适用于设备正在供声时的启动，不得用来替代普通启动验收。

```sh
python3 -B tools/dev_task.py run "$ACTIVE_TASK" -- python3 -B tests/performance/active_output.py
```
