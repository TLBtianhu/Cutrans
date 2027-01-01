# 山房校样台

这是用 Cutrans 0.38 构建 89 的独立 SDK 做的界面替换实验。三个服务分别打包，安装时先给出 `canvas` 和 `schema` 的实现，最后安装使用这两项服务的 `gui`。合成只定义明信片本身，服务包和调校视图都不写进作品。

| 目录 | 包 | 用途 |
| --- | --- | --- |
| [gui](gui/plugin.c) | ridge.desk | 在作品、调校、全图、CUT 之间切换。调校页宽时左右排列，宽度小于 830 点且高度至少 460 点时改为上下排列 |
| [schema](schema/plugin.c) | ridge.controls | 按属性区实测宽度排布。宽度达到 520 点时把横坐标和高度放在同一行，其他作品沿用作者给的布局 |
| [canvas](canvas/plugin.c) | ridge.frame | 保持图像比例，缩至最大适配尺寸的 94%。上边占竖向空白的 44%，下边留得稍多 |
| [postcard](postcard/plugin.c) | ridge.postcard | 生成一张三比二山景，太阳位置、半径及天空色调可调 |
| [probe](probe/plugin.c) | ridge.probe | 仅供失败用例。属性区测得宽度大于零且低于 400 点时，故意把高度字段 `/altitude` 误写成 `/altiude` |

## 复验

在项目根目录运行。用新的任务名替换下文的 `exchange89-repeat`，保持两条命令名称一致。脚本默认读 `out/releases/Cutrans 0.49 · 构建 116`，可设置 `CUTRANS_RELEASE` 指向含 SDK、SDK 压缩包、已签名应用和 Plugins 的同一套发行文件。编译器版本见该 SDK 的 README。

```sh
python3 -B tools/dev_task.py list
python3 -B tools/dev_task.py space
python3 -B tools/dev_task.py start exchange89-repeat
python3 -B tools/dev_task.py run exchange89-repeat -- python3 -B examples/workspaces/exchange/verify.py
```

[verify.py](verify.py) 把两套临时用户、编译缓存、五个安装包、作品和导出副本都放在任务的临时目录。运行结束时删除这些临时文件。通过后在该任务的验收目录留下 `report.json` 和签名桌面程序的离屏快照。测试用 NanoUI 控件事件和 MCP，未测前台实体鼠标、连续播放、跨平台运行或任意第三方合成兼容性。

1. 空配置先装出厂 GUI、Schema、Canvas 和 MCP。新建明信片，保存合成文件、实际依赖和 360 × 240 原始 RGBA 的摘要。
2. 安装并明确选用三个自写服务，逐个卸载出厂包。换一个进程撤掉显式选择，核对可选服务、已装包和同一作品的三项摘要。
3. 在调校页改太阳高度。MCP 挂接同一桌面，读取已改的高度，用当次修订和稳定路径改横坐标。两次修改各自等待落盘并取图。退出后分别用桌面和独立 MCP 重开。
4. 只将 Schema 暂时指向 `ridge.probe`，记录真实挂载诊断。在同一窗口改变尺寸让属性区变宽，核对错误消失、字段恢复、修订和内容不变。最后卸载故障包。
5. 第二个配置只安装三个界面包及合成包。通过桌面从空环境新建明信片、调整、撤销、重做，再用基础命令重开和导出核对。

## 构建 89 实测与操作反馈

在 `exchange89` 任务验收目录里，`report.json` 的 `desktop`、`host`、`sdk` 分别记录桌面、命令行和 SDK 压缩包的 SHA-256。三个出厂界面包卸载完，库里只剩四个自写包和 `ct.mcp`。取消显式指定后仍自动选中三个新服务。合成文件与 360 × 240 原图摘要在替换前后完全相同。导出只依赖 `ridge.postcard`。

- `wide.png` 是 1180 × 740 点的左右布局。缩到 620 × 710 点后，图像移到上方，属性区随之变宽，两个位置字段排在同一行。两种尺寸下，实际图像边界与留白公式的最大偏差分别为 0.40 和 0.44 设备像素。
- 桌面将高度从 62% 调至 74%，生成修订 2。挂接的 MCP 读到这次提交后将横坐标从 66% 改为 35%，生成修订 3。`narrow.png` 和 `reopened.png` 显示两次提交后的结果，重开后合成文本、依赖和原图摘要均与修订 3 一致。
- `bad.png` 和同窗调整前的 `before-resize.png` 字节一致。坏布局使高度字段消失，画面仍可见。改为上下排列后，`recovered.png` 重新显示 74%，错误已清除。故障测试前后修订仍是 3。
- `independent.png` 对应另一套没有 MCP 和三个出厂界面包的配置。桌面新建后改高度、选晚霞、撤销、重做。基础命令重开并导出，修订为 5，高度为 74%，色调是晚霞。

遇到的两处不顺都可以复现。

1. 明信片已选中时，在作品页再次点它，窗口仍留在作品页，尽管设置了 `openRoute`。首轮脚本因此读不到高度控件。现在切换到调校页时显式按一次「调校」。如果脚本需要确定的页面，重选同一合成后应检查 `route`。
2. 340 点宽的面板只显示到 `ridge.probe · ridge.postcard · UnknownUiField · …`，正好省掉了要改的字段。脚本退出报告的 `layoutIssue` 能继续看到 `ui.children[0].path (/altiude)`。建议图形面板允许展开完整错误或复制全文。
