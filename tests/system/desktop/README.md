# 0.49 的单合成窗口

出厂插件包发布后，用 [signed_views.py](signed_views.py) 在同一批签名程序上依次核对 MCP 观察、两人接手同一视图、页面路由、画布挂接和布局被阻塞时的另一条连接。每组都使用新的临时用户，运行记录写入当前任务的 `proof/signed-views.json`。

```sh
python3 -B tools/dev_task.py run 任务名 -- python3 -B tests/system/desktop/signed_views.py
```

在仓库根目录使用已登记的任务。把下面的 `任务名` 换成自己的任务名。冻结前使用仓库的 `sdk` 和环境变量 `CUTRANS_RUNTIME` 指定的签名运行组件绝对路径。已有当前构建的发行目录时，脚本读取其中的 SDK 和运行组件，并核对冻结清单。

```sh
python3 -B tools/dev_task.py run 任务名 -- python3 -B tests/system/desktop/check.py --show
```

这条命令在 macOS 上构建窗口，并用 SDK 打包 `tests/system/fixtures/demo.rows`。点选「左」，按住 Shift 点「右」，左右拖动「读数」可给两行同时加减。直接单击「多值」，输入 0.4 再回车，两行就都会改成 0.4。标题旁的按钮或 ⌘Z、⇧⌘Z 可以撤销和重做。演示使用临时环境，关窗后会清理。

窗口底部的「投影」显示插件根据当前参数计算的值。拖动时，窗口把这一次的修改交给共享核心的 `preview`，用同一插件计算临时结果。例如两行分别为 0.8 和 0.1 时，向右拖动 10 点，预览会显示 1.1，保存的和仍是 0.9。按 Esc 回到 0.9，松手则在一次提交中保存两行。

## 局部画布、动作和独立编辑器

```sh
python3 -B tools/dev_task.py run 任务名 -- python3 -B tests/system/desktop/check.py --layout --show
```

脚本在临时目录给 SDK 的刻度盘示例加上布局和后台动作，用 `Editor.md` 里的示例构建独立编辑器。拖动上方画布时，滑杆、数字和投影同时变化。按 Esc 可取消，移到画外再松手会提交最后一个画内位置。「移动刻度」把位置设到 0.625。「后台移动」只发起任务，查看进度、预览和采纳由主工作区的任务页负责。

右上角「编辑器」可切换到通用检查器，自行填写动作参数，也可选择「水平刻度条」打开第三方编辑器。点「视图参数」切换中线，只改变本窗口的画面。打开同一作品的另一个窗口或重新打开环境时，显示中线仍按默认值初始化。

## 自动验收

冻结后，完整的签名程序回归用

```sh
python3 -B tools/dev_task.py run 任务名 -- python3 -B tests/system/regression.py
```

这条命令还会验证首页、编辑空间、MCP、同帧复看、音视频采样边界和真实音频设备。用 `python3 -B tests/system/regression.py --help` 查看各项名称。只重试某项可在命令末尾加名称，例如 `stall`。同一任务内各轮的结果保存在 `proof/regression.json`，全部项目使用同一批交付物通过时才写入完整的 `proof/joint-check.json`。音视频边界用例需要能用 libx264 编码的 ffmpeg。

单独运行本页开头的 `desktop/check.py` 时，去掉 `--show` 会跑自动验收。`--layout` 只测局部画布、动作和独立编辑器。省略所有选项会把多选、撤销、重做、重开、MCP 交叉读写和画布交互一起测完。测试先创建原生隐藏窗口并绘制两帧，再用 NanoUI 的离屏脚本操作同一个视图。测试核对修订、文件标识、修改时间、摘要及插件实际算出的投影。报告和截图在任务的 `proof` 目录。

```sh
python3 -B tools/dev_task.py run 任务名 -- python3 -B tests/system/desktop/check.py
python3 -B tools/dev_task.py run 任务名 -- python3 -B tests/system/desktop/check.py --observers
```

`--observers` 单独编译两个 NanoUI 视图共享同一个会话的测试程序。它核对未提交的画布拖动只对自己可见，提交后另一个窗口读到新值。两个窗口同时打开第三方编辑器时，它还检查中线像素和开关状态，模拟拖动中关窗、卸载编辑器和关闭最后一个观察者。证据保存在 `observers32.json`。

已有开发版程序可用 `--exe /绝对路径/cutrans-desktop --host /绝对路径/cutrans-headless` 跳过编译。省略 `--host` 时脚本寻找桌面程序旁的 `cutrans-headless`。

## 启动指定合成

独立构建使用 `python3 -B tools/dev_task.py run 任务名 -- zig build --build-file tests/system/desktop/build.zig`，程序位于任务的 `build/bin/cutrans-desktop`。直接运行时明确设置环境变量 `CUTRANS_HOME` 和 `CUTRANS_RUNTIME`，分别指向独立的 0.49 用户目录和带有同名 `.sha256` 校验文件的运行组件，均用绝对路径。按[服务约定](../../../sdk/docs/Frontends.md)安装相应服务。自动验收从正式发行目录安装，预验版用 `CUTRANS_SERVICES` 指定独立服务包目录。

嵌入编辑器和完整编辑器都从 [targets](../../../sdk/docs/Automation.md) 读取画面实际的设备像素矩形。回归用例检查默认布局中按钮没有遮住画面，再拖到指定比例并核对落盘数值。

- `--environment 环境名 --install /绝对路径/插件.cti --create 包名` 会安装插件并新建合成。环境不存在时自动创建。可重复给出 `--install` 来安装依赖。
- `--environment 环境名 --id 编号` 只打开已有合成。编号在窗口左上角。修改通过共享的 `Session.call` 提交，成功后自动保存。重新打开时不恢复选中状态。

以上 `--create`、`--id` 入口只打开一个合成。离屏交互不覆盖系统菜单、真实键盘与输入法、跨屏移动或可见窗口的焦点切换。
