# 琥珀串样

`amber.strand` 是为构建 79 写的独立 C11 测试包。串样包含珠数、金箔和批签，唯一的 `amber.recipe` 投影返回这三个字段。穿珠台有十二格，按下或拖动到第几格就选几颗珠子。分格线开关属于视图。测试时请留意三珠样品，只有它的 `ct_draw` 会故意等五秒再交付酒红色底板。其他珠数用青色底板。投影和交互没有人为延迟。

## 在仓库根复测

下例中的 `amber-repeat` 是新任务名。若已使用过，请换一个名字。使用配套的 macOS 应用、公开 SDK、Python 3.9 以上和 Zig 0.17.1。

```sh
python3 -B tools/dev_task.py list
python3 -B tools/dev_task.py start amber-repeat
sdk="$PWD/out/releases/Cutrans 0.49 · 构建 116/SDK"
python3 -B tools/dev_task.py run amber-repeat -- python3 -B examples/slow_callbacks/amber/check.py "$sdk" --theme dark
python3 -B tools/dev_task.py run amber-repeat -- python3 -B examples/slow_callbacks/amber/check.py "$sdk" --theme light
```

脚本自行调用 SDK 的 `pack.py`，安装至临时用户目录，在空环境创建三份合成，随后退出初始化进程。真实桌面以静音离屏模式启动，四条 `mode="attach"` 连接必须看到同一个已打开空间。所有操作经桌面控件和公开 MCP 完成。测试后退出桌面，再由独立进程重开并核对三份投影。

## 怎么判断通过

脚本在 `$CUTRANS_PROOF_DIR` 的主题子目录写入 `amber.json`、`during.png` 和 `after.png`。检查时先看 JSON 中的 `callbacks` 和 `steps`。插件直接向标准错误输出绘制开始、结束标记，同一回调共用一个 token。时间戳 `at` 是系统时间的纳秒数，`msFromA` 是从甲的慢绘制开始算的毫秒数。甲的画幅为 173×61，丁为 197×51，其他尺寸来自桌面。桌面可能重复请求同一画面，脚本逐个检查慢回调。

1. 桌面和甲同时绘制一号三珠样品，丁同时绘制三号三珠样品。脚本见到两个 MCP 回调都开始后，才让乙修改二号批签。丙回读“夏”和修订 4。丙再把一号改为七珠，乙回读修订 5。
2. 桌面切换到二号，在检查器勾选金箔。乙应在所有慢回调返回前读到金箔、先前写入的批签和修订 6。两张截图分别拍于慢绘制结束前后，用系统解码器抽检青底、金珠与旧的酒红底。它们能核对两个时点的显示，不能证明中间每帧都没有闪动。
3. 甲的旧观察须报 `StaleInput`。同一时间，丁绘制的三号没有改过，返回修订 3 的观察号仍可按下并预览五珠。取消后合成仍为三珠，修订仍为 6。甲重新取图，按下并松手改为十珠。丙确认修订 7 并等待保存。桌面结束时仍选中二号。
4. 新进程重开，确认一号十珠、二号八珠加金箔且批签为夏、三号三珠。没有实现或测试音频播放。

## 使用 SDK 时遇到的两处疑问

- `Execution.md` 解释过期策略，`Gestures.md` 给出了成功取图后的用法。我第一次接入时仍需实测才能确定，慢编辑图失效的 `StaleInput` 在本例由 `observe` 直接返回。建议在编辑图示例补一个捕获该错误后重新观察的分支，并说明无关修订下旧观察号仍可能可用。
- `Automation.md` 介绍了 `live` 和截图，`README.md` 介绍了附着。若把二者放进同一个小例子，给出启动离屏窗口、等回调标记、从 `env.list` 找到空间并连接的顺序，会更容易区分“动作已发出”和“窗口仍在处理慢请求”。本例用标准错误流标记这段窗口，未依赖固定的桌面启动耗时。
