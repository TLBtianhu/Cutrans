# 出厂插件开发

在 [src](src) 下按技术包名找实现。例如修改声像权重看 [ct.pan/plugin.zig](src/ct.pan/plugin.zig)，查混音台怎样调用它看[混音与分轨](src/ct.mixer/README.md)。按中文名、包名或能力查[插件索引](../docs/插件索引.md)，查编译结果和安装收据看[开发目录](../docs/开发目录.md)。从零写插件先读[作者说明](../sdk/Claude.md)。

| 位置 | 用途 |
| --- | --- |
| `src/<包名>/plugin.json` | 声明技术名、接口和包依赖。技术名与目录名相同 |
| `src/<包名>/plugin.zig` | 业务入口。只提供声明的包可省略。该包专用的系统适配放在本包 `platform/` 下 |
| `src/<包名>/build.json` | 可选的编译设置。指定目标、共用源码模块或系统桥接文件 |
| [shared](shared) | 多个包共同编译的源码，按职责组织。改动一份后，要重编使用它的各包 |
| [native](native) | 本机语音引擎源码。由独立脚本编译后作为附件接入 |
| `assets/<包名>/` | 作者准备用于装配的附件，如本机引擎和示范音色 |
| `dist/<包名>/<目标>/` | 作者的编译结果。含 `<包名>.cti`、构建记录 `build.json` 和可选的附件目录 `files/` |

包目录都在 `src` 的第一层。清单决定它能做什么，一个包可以同时声明合成和播放器。新增或改名后用 `python3 -B tools/plugins/catalog.py --write` 更新索引，提交前用 `--check` 复核。工具从清单和编译配置读取包名、标题、能力和依赖，查询时无需先编译。

## 构建并核对一个包

在仓库根运行。下面用构建 116 的冻结 SDK 编译 `ct.pan`，每轮开发换一个未使用的任务名。已有任务时沿用它，从 `run` 开始。

```sh
python3 -B tools/dev_task.py list
python3 -B tools/dev_task.py space
python3 -B tools/dev_task.py start pan-local-01
python3 -B tools/dev_task.py run pan-local-01 -- python3 -B tools/plugins/plugin.py build ct.pan --sdk 'out/releases/Cutrans 0.49 · 构建 116/SDK'
python3 -B tools/dev_task.py run pan-local-01 -- python3 -B tools/plugins/plugin.py check ct.pan --sdk 'out/releases/Cutrans 0.49 · 构建 116/SDK'
```

[ct.pan 的编译设置](src/ct.pan/build.json)选择了 `portable64`，因此从仓库根看，结果在 `plugins/dist/ct.pan/portable64/ct.pan.cti`。普通 Apple Silicon 包用 `aarch64-macos`，纯声明包用 `any`。目标的适用条件见[平台约定](../sdk/docs/Platforms.md)。

[构建工具](../tools/plugins/plugin.py)在独立目录调用公开打包器。指定一个包时，它会带上该包的依赖做校验，仅更新指定包的作者产物。`check` 对照当前源码、SDK、CTI 和附件核对构建记录。改动算法后还要实际复测音画结果，最后按[任务收尾说明](../docs/开发任务与构建回收.md)验收、回收。

如果编译后桌面仍使用原来那版，先核对正在运行的用户目录和安装收据。编译只写作者的 `dist`。发布到模拟服务器、让用户安装或更新，是后续的两个步骤。位置和检查方法见[存储与分发规范](../docs/存储与分发规范.md)。

## 为一个全新的宿主构建生成交付包

先在托管任务中用 `tools/release/build_release.py --freeze` 冻结宿主和 SDK。下面两步在**没有出厂归档**的新发行目录上执行。将 `TASK` 设为已登记的任务名。

```sh
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tools/release/release_plugins.py --keep-dist
python3 -B tests/release_layout.py --compare-sources
```

[发行脚本](../tools/release/release_plugins.py)核对本次冻结的 SDK，将其与业务源码复制到独立临时目录打包。它从空目录生成三份交付物。开发测试用的 CTI 与公共 Schema 放在 `Plugins`，供下载的索引和对象放在 `插件仓库`，离线收据与文件放在 `Packages`。只有本机语音引擎和示范音色会从作者附件目录取出。宿主应用、模拟服务器和模拟用户均不随这条命令改动。

`--keep-dist` 在交付核对通过后把同一批作者产物另存到 `plugins/dist` 对应的包和目标目录。省略时不改原来的作者产物。另行发布到本地模拟源时，先确认仓库内的全部包使用当前 ABI。若只更新个别插件，沿用上面的单包构建流程和 [发布工具](../tools/plugins/publish.py)。

## 区分共用源码和运行时依赖

[ct.mixer 的编译设置](src/ct.mixer/build.json)用 `modules.location` 指向 [tracks/Location.zig](shared/tracks/Location.zig)。这个路径从包目录起算，Zig 用 `@import("location")` 引入代码。混音台、分轨、单轨提取和谱面分轨各自把它编入自己的包，安装时没有单独的 `location` 包。

同一个混音台还会调用 `ct.pan` 提供的函数。因此它在 [plugin.json](src/ct.mixer/plugin.json) 的 `requires` 声明需要该包，在 `link` 声明运行时要把两份位码链接在一起。只需要某类服务时看[服务选择规则](../sdk/docs/Availability.md)。

在仓库根运行下面三条命令，依次查中文名、查谁需要 `ct.pan`、查哪些包编入了真峰值算法。

```sh
python3 -B tools/plugins/catalog.py --find 混音
python3 -B tools/plugins/catalog.py --reverse ct.pan
python3 -B tools/plugins/catalog.py --shared sound/true_peak.zig
```

直接搜 [true_peak.zig](shared/sound/true_peak.zig) 的文件名只能找到 [loudness.zig](shared/sound/loudness.zig)。`--shared` 沿着编译配置和相对导入继续查，能找到 [ct.listen](src/ct.listen/build.json)、[ct.sound](src/ct.sound/build.json) 和 14 个通过 [graph.zig](shared/sound/graph.zig) 引入算法的效果器编辑器。改算法后，除了测量峰值和限幅后的样本，还要核对[限幅器编辑器](src/ct.fx.limiter.editor)里的输入输出曲线。查询的第二行列出其他下游包。它们的构建记录包含依赖源码的摘要，即使自身的位码不变，也需要重新构建才能通过 `check`。

[文字排版](shared/text)和[语音](shared/speech)各自按用途共享。字幕合成与字幕编辑器都用 [Caption.zig](shared/text/Caption.zig) 计算绘制位置。配音也会用到 [unicode.zig](shared/text/unicode.zig) 里的文字长度和空白处理。[Speech.zig](shared/speech/Speech.zig) 提供发声接口，识别和对齐使用 [Recognition.zig](shared/speech/Recognition.zig)。调整字幕排版无需重编配音。

要把现有插件交给另一位作者，可用 `tools/plugins/plugin.py export` 指定包名、`--sdk` 和 `--out`，输出到新的独立目录。工具会带上声明依赖、递归引用的共享源码、公开 SDK 和构建工具。例如 [ct.tts](src/ct.tts/build.json) 和 [ct.speech.apple](src/ct.speech.apple/build.json) 都用 [speech/Speech.zig](shared/speech/Speech.zig)，只复制一个包目录会缺这份源码。系统 SDK、编译器和外置附件另行准备。

进入导出的作者目录，用 `python3 -B tools/plugins/plugin.py build --all` 编译，再用 `python3 -B tools/plugins/plugin.py check --all` 核对。含本机桥接源码的包（如 `ct.speech.apple`）需要在编译机准备 `llvm-link 22.1.8`。若它不在可执行程序的搜索路径中，把 `CUTRANS_LLVM_LINK` 设为该程序的绝对路径。该工具负责把 Zig 和桥接文件编译出的位码合成一份，用户安装时无需另装。

## 分开安装合成和编辑器

[多轨剪辑](src/ct.edit/plugin.json)负责合成、定位和剪辑动作。计算机只安装这个包和它的 `requires` 就能渲染剪辑，作品里引用的其他合成各自带入自己的依赖。作者若要在画面上移动片段，再装[剪辑编辑器](src/ct.edit.editor/plugin.json)及其依赖，其中 `ct.timeline` 提供共享取景。编辑器依赖合成，合成不反向要求编辑器。

用 `editors` 查询当前合成可选的完整标识。剪辑编辑器提供 `ct.edit.editor/main` 和 `ct.edit.editor/timeline`，后者可填入检查器的 `timeline` 槽位。第三方包声明相同的 `target` 和 `slot` 就能提供替代选项。混音台有[推子](src/ct.mixer.faders)、[矩阵](src/ct.mixer.matrix)、[空间](src/ct.mixer.spatial)三个独立包。调用方应读取声明，不能根据合成包名拼接编辑器名。

编辑器按[当前现场](../sdk/docs/ViewFiles.md)保存私有设置和共享取景。要和工作区对齐横坐标，用 [presentation.ruler](../sdk/docs/Editor.md#谁来画标尺) 告知 GUI 由谁画尺，再用 [plot](../sdk/docs/Geometry.md) 发布该帧的实际绘图区。点击和拖动沿用按下帧的映射。

在托管任务中用 [compute.py](../tests/system/evaluation/compute.py) 复验。它从空用户开始，只装 63 种合成用到的 81 个包，先取一帧原始画面，再加上 PNG 和 WAV 编码器比较全部投影。装上编辑器、卸载编辑器和补装剪辑编辑器分别用新进程执行，每次都重开同一作品。脚本核对作品文件和投影始终不变，导出的环境只带计算依赖。缺包时应恢复目标和位置，补装后应恢复完整视图。

```sh
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/evaluation/compute.py --release 'out/releases/Cutrans 0.49 · 构建 116'
```

## 声音组件和资源包

[ct.speech](src/ct.speech) 只声明[发声接口](../sdk/docs/Speech.md)。[ct.speech.apple](src/ct.speech.apple) 调用 Mac 系统音色，[ct.speech.gsv5](src/ct.speech.gsv5) 带有本机发声引擎。示范音色和私人模型使用 [ct.speech.assets](src/ct.speech.assets) 声明的资源格式。字幕和 GSV5 分别依赖 [ct.speech.asr](src/ct.speech.asr)，用于识别录音。识别包再调用 [ct.mlx](src/ct.mlx) 提供的 [MLX 库和共享分配器](native/ct.mlx)，借还接口见[运行实例](../sdk/docs/Instances.md#共用原生分配器)。

[引擎构建脚本](../tools/plugins/speech.sh) 从[本机语音引擎源码](native/ct.speech)和 MLX 源码生成三组独立附件。发行流程分别从 `assets/ct.mlx`、`assets/ct.speech.asr` 和 `assets/ct.speech.gsv5` 装配。示范音色的原始素材放在 `assets/ct.speech.samples`。发行仓库和安装目录各自保存一份，应用运行时只读已安装的包。

MLX 提供者首次取得原生库时使用 128 MiB 的空闲缓冲指导值。若库已有更小的限额，沿用较小值。库在分配时执行策略，刚归还的块可能使瞬时读数超过指导值。关闭一个模型只归还它自己的数组，另一个模型仍可复用空闲页。闲置时的 `warning` 会清空空闲页，最后一份原生引用退出时清理并恢复原来的限额。运行期间其他使用者已调过限额时保留新值。

下列命令假定在仓库根，已按 [AGENTS.md](../AGENTS.md) 登记任务并将名字赋给 `TASK`。重新构建时先选一个**新目录**接收输出，引擎脚本拒绝覆盖。下面的装配步骤会更新作者产物，发布前请核对变更。

```sh
sdk="out/releases/Cutrans 0.49 · 构建 116/SDK"
assets="plugins/assets/native-$TASK"
python3 -B tools/dev_task.py run "$TASK" -- sh tools/plugins/speech.sh "$assets" "$sdk"
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tools/plugins/plugin.py build ct.mlx ct.speech ct.speech.assets ct.speech.asr ct.speech.apple ct.speech.gsv5 --sdk "$sdk"
for name in ct.mlx ct.speech.asr ct.speech.gsv5; do
  python3 -B tools/dev_task.py run "$TASK" -- python3 -B tools/plugins/plugin.py attach "$name" --sdk "$sdk" --files "$assets/$name"
done
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tools/plugins/speech_resources.py \
  --samples plugins/assets/ct.speech.samples --dist plugins/dist \
  --speech-api 'out/releases/Cutrans 0.49 · 构建 116/Plugins/Schemas/ct.speech.assets'
```

`tools/plugins/plugin.py build --all` 处理 src 中的 123 个包，代码重编时保留已装配的外部附件。发布仓库另含由单独原料制作的示范音色，共 124 个包。语音权重和个人声库留在用户自己的目录里。不要把含有这些内容的用户目录用作素材源或发布输入。

## 首次交付时的核对

先由 [factory.py](../tools/plugins/factory.py) 在独立目录从冻结 SDK 重建出厂归档，另用 [publish.py](../tools/plugins/publish.py) 从作者产物发布到空白来源。用 `publish.py export --all --output 新目录/Packages` 导出最新离线包。制作发行快照时单独复制来源目录，保留 index.json、packages 和 objects 三者的一致性。开发机器的用户不参与构建。

[release_layout.py](../tests/release_layout.py) 默认检查签名、构建输入、公开 SDK、出厂归档、仓库、对象和离线包。要同时核对当前源码与出厂归档，加 `--compare-sources`。另有 `--compare-initial` 用于作者产物、模拟源和用户收据与该次交付完全一致的场景。首次同步后先做一次完整核对。日常开发继续发布新包后，开发目录与发行快照可以分别演进。
