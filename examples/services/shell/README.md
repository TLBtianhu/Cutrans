# 浮光 · 独立参数台

构建 87 的交付版 SDK 可以独立做出 AppKit 窗口。给它已经打开的空间号和合成号，它从公开声明里找出数值范围，松开滑杆后试算画面，点「提交调整」才写入。另一位操作者改过作品后，点「重新读取」可看到新值。重读会丢弃当前窗口的未提交草稿。

## 最短复现

在仓库根目录选一个未用的任务名。以下命令假定 Apple Silicon Mac、macOS SDK、Zig 0.17.1 和 Python 3.9 以上可用。测试需要登录图形桌面。

```sh
python3 -B tools/dev_task.py start shell87check
python3 -B tools/dev_task.py run shell87check -- python3 -B \
  "$PWD/examples/services/shell/exercise.py" \
  "$PWD/out/releases/Cutrans 0.49 · 构建 116"
```

脚本只把指定的发行目录当输入。它调用其中的 SDK/pack.py，打包本目录两个包及 SDK 附带的 demo.scale 和 demo.dial。新建临时 CUTRANS_HOME，安装同批 ct.mcp、ct.png 和这四个包。启动签名的 cutrans-headless serve 后，通过 SDK/client.py 的 MCP 附加连接操作合成。窗口从同一批应用的 cutrans frontend 启动。临时包、环境和图像都在任务的 scratch 子目录，脚本退出时清理。验收记录位于任务的 proof 目录。

要在其他已准备好的独立测试环境中手动操作，先通过 install 装好 tidal.window，需要图像时再安装 encode.png 提供者。让运行时保持打开，确认环境变量 CUTRANS_HOME 相同。把命令中的 s1 和 1 换成 open 与 create 返回的编号。

```sh
"$PWD/out/releases/Cutrans 0.49 · 构建 116/Cutrans 0.49.app/Contents/MacOS/cutrans" frontend tidal.window s1 1
```

## 分工与实测

- [窗口](window/plugin.m) 声明 [frontend 服务](window/plugin.json)，由自己的 NSWindow、事件循环和控件构成。它只把 ct_endpoint 借出的连接交给串行工作队列。退出时先等待工作结束。CT 与 CTV 留在调用线程。通过 state 和 discover 取合成标题及字段定义，通过 read 保留原始修订，preview 试算，patch 只提交发生变化的字段，observe 取实际投影。跨进程使用 PNG 或 JSON，收到图像后立即归还帧号。
- [海岸余晖](seascape/plugin.c) 是独立的 C 合成，按 [逻辑声明](seascape/plugin.json) 输出 RGBA8。窗口没有硬编码它的字段名。另一个测试目标是 SDK 示例 demo.dial，复用同一份窗口位码。
- [联调脚本](exercise.py) 的后台探针通过 AppKit 控件自己的 action 触发操作。截图来自可见 NSWindow 的实际视图树，含标题栏。脚本未模拟系统鼠标、键盘或前台切换。results.json 记录每次观察的窗口号、视图、逻辑、草稿和收到的 PNG 摘要。图像比较使用 800 × 450 的原始 PNG 字节，排除标题栏、光标等窗口像素。

| 验证点 | 构建 87 结果 | 证据文件 |
| --- | --- | --- |
| 初始服务 | 只有 mcp、encode.png 与自写的 frontend。作品包依赖仅有两个示例及海岸余晖 | results.json |
| 共编 | GUI 先把太阳高度从 56% 调至 78%，预览不改作品，提交升至修订 2。MCP 改暖度到 84% 后修订为 3 | begin.png、after.png |
| 关闭和重连 | 同一具名视图的连接数从 2 到 1 再回到 2。新窗口继承 MCP 移到的 2.50 s 游标 | reopen.png |
| 冲突与合并 | GUI 草稿 44% 与 MCP 的 33% 冲突，宿主拒绝旧提交，窗口保留草稿。重读后重新调至 44%，同时 MCP 改暖度到 67%，两项成功合并 | conflict.png、results.json |
| 跨合成 | 刻度盘自动显示一个范围为 0 到 1 的滑杆，调整后窗口和 MCP 都得到 0.625 | dial.png |
| 退出后再启动 | env.flush 与重开均为修订 8，太阳高度 44%、暖度 67%。两端的 PNG 摘要相同。新运行时的视图时间回到 0 s | from-disk.png、results.json |

## 接口与范围

本例按字段名顺序选取最多两个顶层、有最小值和最大值的 number 或 integer，只展示图像与 JSON 投影。实测为两个 number 合成。固定深色窗口，按操作读取更新，未验证自动推送、全量表单、播放或大工程性能。

构建 87 的 Tools.md 主要列输入。实际回包里 read 的逻辑位于 value，discover 的声明在 plugins 数组中。调试自定义窗口时可先通过 MCP 读这两项确认。为了仅凭合成号找到标题和包名，窗口首次读取了整个 state 的 comps 字段，其他合成的完整逻辑也随响应传过来。若独立前端要频繁列出大型作品中的合成，建议增设只读编号、标题和包名的轻量查询，并在公开文档中附上上面两项的响应示例。
