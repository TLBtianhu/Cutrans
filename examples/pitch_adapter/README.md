# 40 秒连音的独立调音试验

此目录只放验收用源码。测试将[公开 SDK](../../sdk/README.md)、本目录的两个包和独立调音项目的 `src/**/*.zig` 与 `NOTICE.md` 复制到托管临时目录，使用 SDK 的 `pack.py` 编译。全程不启动独立软件，不读取其工程、录音和构建缓存。内核默认从仓库同级的 `调音插件开发` 读取，可用 `--kernel` 指定其他只读源码目录。两个包都只安装到本次新建的测试环境。

- [test.vowel32](tone/plugin.c) 生成基频 200 Hz 的连续测试元音。分析覆盖上游 48 kHz 时间轴的第 576001 帧至第 2496001 帧，左闭右开。起点故意比 12 秒多一帧，能测出偏移被重复添加、漏加或截到整秒的问题。
- [test.pitch32](tune/plugin.zig) 的后台动作调用 `repair.analyze` 与 `melody.detect`，要求检测到一个至少 39.9 秒的长音。再用 `melody.split` 切成两个首尾相接的音符，保存音高帧、时间基准、音符区间与中心音高。该试验只接受上述固定信号和范围，换素材后需要重新分析。
- 读取时依据 `melody.moveTime` 调整两音之间的边界，`melody.Playback.need` 按绝对输出帧给出需要的上游区间。插件只在这个区间按固定分析率读原声，再由 `Playback.read` 生成目标采样率的信号。实例缓存只持有自己的帧、查找表和播放进度，清空后能从分析素材恢复。
- [参数布局](tune/plugin.json) 使用公共列表和滑杆。两颗音符的移调分别写入 `/notes/@head/shift`、`/notes/@tail/shift`，单位为半音。分界偏移用 48 kHz 帧数表示。

## 复验

在仓库根目录执行。将命令中的任务名替换为本轮登记的任务，`SDK`、`HOST` 和 `RUNTIME` 分别指向当前 0.46 的独立 SDK 目录、无界面宿主与配套 LLVM 运行组件。

```sh
python3 -B tools/dev_task.py run 任务名 -- python3 -B tests/system/authors/pitch.py --sdk "$SDK"
python3 -B tools/dev_task.py run 任务名 -- python3 -B tests/system/authors/pitch.py --sdk "$SDK" --host "$HOST" --runtime "$RUNTIME" --device
python3 -B tools/dev_task.py run 任务名 -- python3 -B tests/system/playback/stall.py
```

第一条只用 SDK 模拟。在指定宿主后，[验收脚本](../../tests/system/authors/pitch.py) 通过隔离 MCP 会话分析、试听草稿、采纳素材、撤销和重开。两条路径都按 44.1、48、96 kHz 的输出率分别检查波形和模型引擎。测试把音符分界向后移动 12345 帧，前后两音分别升 1、3 个半音。保留整段前后的重采样滤波边缘，对更远的静音区单独断言。将整段 Float32 样本与变块长拼接、跨分界的剪口、负时间、随机跳播和连续片尾取样逐字节核对，并检查移调后的基频能量。

`--device` 通过 MCP 在指定宿主内同时启动波形和模型两路播放。播放期间重新分析 40 秒元音、导入 128 MiB 合成样本并等待落盘。设备每路累计交付 39 秒后，将该路尾音从升 3 个半音改为降 2 个半音。累计交付至少 40 秒后停止，按设备实际切换的帧号拼接修改前后的离线结果，核对左右声道逐样本累积的校验和。CoreAudio 真实设备回调先计量、再写零，保持系统音量不动。改用 `--playback` 会单独编译[模拟播放测试](../../tests/system/playback/playback.py)，省略这两个选项时只测 MCP 离线取样。

设备测试的 `edit_to_callback_ns` 从客户端发起提交算到设备回调首次取到新修订样本，单位纳秒。它不包含声卡输出缓冲、数模转换或扬声器延迟。MCP 的 `patch_to_tail_block_ms` 另计提交到取回片尾 1600 帧 WAV 的往返时间，单位毫秒。

第三条命令用[主线程停顿测试](../../tests/system/playback/stall.py)独立核对已冻结的 macOS 应用，输入为专用测试正弦波。主窗口开始播放，第二个窗口跟随，MCP 同时从另一处开始试听。仅对这次隐藏窗口进程加载的[探针](../../tests/system/playback/stall.c)在系统主队列内分别休眠 0.5、2、5 秒，并用主线程编号、实测时长、阻塞期间的 MCP 请求耗时和两路设备计数交叉核对。第一个窗口暂停再跟随时，另一个窗口继续播放。通过 MCP 停机后，还要按累计交付的帧数重新离线取样，比对校验和。无界面部分另测改音量、跳播、无关编辑和独立停止。结果记入 `stall-all.json`。

验收目录生成 `pitch-mock.json` 或 `pitch-host.json`。宿主测试还保存末尾一秒的原音、波形和模型试听 WAV。试听文件量化为 PCM16，逐字节比较使用量化前的 Float32。
