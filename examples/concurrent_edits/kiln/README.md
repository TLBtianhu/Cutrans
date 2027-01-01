# 瓷窑试烧

用构建 116 的公开 SDK 和应用复验同一空间的并发提交。仅用作测试。目标温度在 1280 至 1282 °C 时，校验故意等待约 5 秒。目标超过耐温就拒绝。插件仅向标准错误流报告起止，外部脚本用同一个单调时钟记录收到标记和读回应答的时间。

从仓库根目录执行。以下示例使用新任务名，已登记任务可直接复用对应的 run 命令。

```sh
python3 -B tools/dev_task.py list
python3 -B tools/dev_task.py space
python3 -B tools/dev_task.py start kiln81-replay
python3 -B tools/dev_task.py run kiln81-replay -- python3 -B examples/concurrent_edits/kiln/check.py "out/releases/Cutrans 0.49 · 构建 116/SDK"
```

脚本从空配置打包、安装并建三份合成。静音离屏桌面就绪后，五路 MCP 分别附着，三个连接基于修订 3 提交慢请求。等三次校验都开始，第四个连接改写三份计划，第五个连接读回修订 4 至 6。窗口自动点选第一份的上釉开关，再由第五路读回修订 7。脚本会检查这四笔读回都早于任一慢校验结束。

- 第一份改保温到 32 min、开启上釉。插件校验只读目标温度和窑具耐温。合并后这两个输入都没变，宿主复用第一次通过的判断，目标 1280 °C 和这两项设置都保留。
- 第二份把目标改为 1190 °C。原 1281 °C 的写入收到 `Conflict /peak`。
- 第三份把耐温降至 1200 °C。原目标 1282 °C 与新上限重新校验，收到 `PluginValidationFailed`，目标仍为 1100 °C。

最终修订应为 8。脚本直接统计插件回调，三个提交分别应有一次、一次和两次慢校验。桌面退出后再独立打开环境，逐项比对全部数据。重开含 1280 °C 的计划会重新执行慢校验，校验记录只在当前编辑空间保留。

验收目录里的 `timeline.json` 记录相对秒数。看其中的 `slow-validation` 条目，`invocations` 是当次慢校验次数，`requestSeconds` 是请求耗时，`callbackSeconds` 是各次回调耗时。`glaze.png` 和 `final.png` 分别显示点选上釉时与提交后的界面。窗口脚本预留的两秒用于建立连接，不能据此推断点击延迟。
