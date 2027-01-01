# 独立插件示例

第一次写插件，先看 [SDK 的最小示例](../sdk/README.md)。这里按要验证的能力收录不同作者的实现。当前清单使用 [Cutrans 0.46 / ABI 46](../sdk/docs/Contract.md)。目录名用于找源码，安装、引用和选择编辑器时用各自 `plugin.json` 里的包名。

| 想做什么 | 从这里开始 |
| --- | --- |
| 用字段生成表单，再加交互画布 | [帧数预算](forms/auto/README.md) · [拍摄场记](forms/layout/README.md) · [取景器](forms/canvas/README.md) |
| 做一份能编辑的合成 | [暮湾](compositions/sunset/README.md) · [补货单](compositions/restock/README.md) · [双声道校准](compositions/stereo/) · [素材字节取样](compositions/scope/verify.py) |
| 让插件读取其他包的数据，或嵌入编辑器 | [可选色谱](dependencies/blend/README.md) · [织样](dependencies/swatch/README.md) · [字幕按行读取](dependencies/dwell/README.md) |
| 用 Zig 写插件、声明计算库 | [双路时差仪](zig_plugins/ember/README.md) · [夜花图](zig_plugins/petal/README.md) · [独立工作区](zig_plugins/orbit/) |
| 在多个编辑器、位置和观察者之间切换 | [共享取景与定位](navigation/README.md) · [编辑器单独发包](editor_packages/README.md) · [现场保存、恢复与拾取](view_entries/README.md) |
| 沿引用换算时间，核对变速和定格 | [三相星盘、狭缝摄影、终点线与换瓶时钟](time_mapping/README.md) |
| 替换桌面、命令入口、表单或画布 | [服务](services/README.md) · [单画布工作区](workspaces/single/README.md) · [双画布工作区](workspaces/pair/README.md) · [跨入口交接](workspaces/carry/README.md) |
| 接入独立程序，比较相同输入下的输出 | [图像与音频](native_adapters/) · [潮沟、测距与星环](media_kernels/) · [调音适配声明](pitch_adapter/README.md) |
| 检查交互渲染、后台计算或纹理传递 | [三棱镜](interactive_rendering/prism/README.md) · [工作线程](async_delivery/README.md) · [Metal](metal/README.md) |
| 在插件故意等待期间继续编辑 | [绘图、定位与估算](slow_callbacks/README.md) · [并发校验](concurrent_edits/kiln/README.md) · [过期输入](concurrent_edits/moss/README.md) |

## 复验

在仓库根目录，使用[已登记的开发任务](../docs/开发任务与构建回收.md)。例如修改镜头时长后，应看到 `cutFrames` 为 156、`totalFrames` 为 180。后者包含两端各 12 帧的预留。

```sh
d="$PWD/out/releases/Cutrans 0.46 · 构建 109"
python3 -B tools/dev_task.py run "$task" -- python3 -B "$d/SDK/mock.py" examples/forms/auto --values '{"duration":6.5}'
```

复验桌面交互时，使用同一发行目录的应用、SDK 和 Plugins。暮湾验证拖动、取消和窄窗操作。字节取样用两种表单修改同一组参数，再把素材交给另一个空用户，导出原件逐字节比较。

```sh
python3 -B tools/dev_task.py run "$task" -- python3 -B examples/compositions/sunset/verify.py "$d"
python3 -B tools/dev_task.py run "$task" -- python3 -B examples/compositions/scope/verify.py "$d/SDK" "$d/Cutrans 0.46.app"
```

[打包测试](../tests/system/authors/examples.py)使用四组基础用户验证安装和重开。同名变体各用独立空用户。两个工作区示例 `pair` 和 `single` 都把 GUI 包命名为 `tide.desk`，依赖的合成却不同，各自使用空用户。外部调音项目单独维护，测试只校验 `test.pitch32` 的声明。

专项验证见[独立作者测试](../tests/authors/README.md)。旧构建的读数、截图、任务名保留原始出处，复验时请以当次报告为准。早期工程和旧格式示例留作历史资料。
