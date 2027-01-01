# 温室水量 · 离屏桌面与 MCP 互验

沿用同一份作者源码和相同温室数据。公开 SDK 的 `Automation.md` 给出了离屏启动、脚本、语义标识、交互等待和截图用法。独立进程入口与具名视图分别见 `Frontends.md`、`Views.md`。

按本目录 README 的方式先登记任务，另跑以下命令。桌面脚本使用独立的临时用户，重新打包插件并安装所需服务，不需要事先跑纯 MCP 实验。

```sh
python3 -B tools/dev_task.py run garden-recheck -- python3 -B tests/authors/shared_selection/desktop.py 'out/releases/Cutrans 0.46 · 构建 109'
```

1. GUI 在完整编辑器中按 `row/beds/@east` 选中同名第二行。此时应显示 85% 水量。脚本保存截图和可见控件状态，然后运行两秒真实事件循环。
2. MCP 从 `env.list` 和 `view.list` 得到窗口所在空间和视图，再用 `view.attach` 挂接。核对共享选择、编辑器设置和画布高亮均指向东坛。通过带有当前 `generation` 的 `view.update` 把选择改成西坛，再次核对三处状态。
3. GUI 重新读取两个控件的 `selected`。此时应只勾选第一行并显示 35% 水量。回到舞台后应高亮左侧水位框。操作期间作品值及修订不变。

证据在该任务验收目录的 `desktop/`，含 `east.png`、`west.png`、`stage.png` 和 `report.json`。测试采用 1080 × 720 点离屏窗口，未操作前台窗口或实体鼠标。
