# 礼堂座位图

独立作者用构建 95 的公开 SDK 打包 Zig 插件，使用配套应用及 Plugins 的 MCP、GUI 服务和所需依赖。在已登记任务内执行，最后一个参数是同时包含 SDK、应用和 Plugins 的发行目录。

```sh
python3 -B tools/dev_task.py run 任务名 -- python3 -B tests/authors/target_directory/check.py "out/releases/Cutrans 0.49 · 构建 116"
```

每次都新建临时用户。测试预置 20 排，每排 24 席，两条过道。青色代表空闲，带白线的橙色代表已预订。座位按数组顺序排列，身份由宿主分配。按下时记录键，松开时按该键切换一次预订状态。合成只投影余位总数。

- 依据 SDK 的 Automation.md 和 Canvas.zig，用同一份矩形绘制、发布目标和命中。每张图仍完整绘制 480 席。
- 依据 Frames.md，首个 observe 只计数且不取图。对同一帧用 frame.targets 跳过 468 项取 3 项，以中间座位的键精查。取 32 × 24 的裁片，缩至 16 × 12，用 frame.point 还原原图坐标并核对命中的键，再按 Gestures.md 发送 down、up。
- 按 Objects.md 读取三个稳定路径，检查第 470 席由已预订变为空闲，两侧仍空闲，余位由 411 变成 412。复查旧帧仍表示已预订，新帧与独立进程重开后均能看到新值。
- 启动签名应用的离屏窗口，通过 MCP 附加并打开 frame.watch，按编辑器、画布和修订找到桌面帧，在该帧上按键读取同一个座位。保存 result.json 和 seats.png 至任务证明目录。点选经 MCP 完成，桌面只复看。

最初验收用构建 95 的 SDK、应用和 CTI，ABI 为 40。当前复验请使用同批的 0.49 SDK、应用与服务包。
