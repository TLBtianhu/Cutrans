# 亚麻整经单 · flax.warp

这是构建 79 的独立 C11 示例。织件保存在 `runs` 对象数组内，`$id` 跟随织件。可在检查器加行、换序和改成品长。打开“估算单根经线裁长”，在参数表单选织件后执行。动作只写该行的 `warp`，单位为厘米。投影 `flax.cutlist` 逐行附带 `matchesEstimate`，用于判断已填裁长是否符合示例估算。

示例给成品长 `L` 加 10% 织缩余量，向上取整到厘米，再加 30 cm 上机余量。160 cm 的围巾由此得到 206 cm。这组余量是测试假设。动作通过 `byKey` 访问织件，宿主自动记录实际读取的 `/runs/@行键/length`。校验时无关行的移动或改长可以合并。若有人改了本次取用的成品长，即使他没碰裁长，旧估算也应失效。

## 复测

从仓库根执行。示例中的任务名用于新一轮测试。同名任务已登记且未回收时，复用它、略过 start。构建机须具备本版 SDK README 所列的 Zig 及 Python。

```sh
python3 -B tools/dev_task.py list
python3 -B tools/dev_task.py space
python3 -B tools/dev_task.py start flax-recheck
sdk="$PWD/out/releases/Cutrans 0.49 · 构建 116/SDK"
python3 -B tools/dev_task.py run flax-recheck -- python3 -B examples/slow_callbacks/flax/check.py "$sdk"
python3 -B tools/dev_task.py run flax-recheck -- python3 -B examples/slow_callbacks/flax/check.py "$sdk" --cpu
```

脚本只用同一发行目录里的 SDK 和应用。每次在托管的临时目录内打包、安装、建立独立测试用户和环境。静音桌面运行 NanoUI 的真实事件循环，四个独立 MCP 客户端以 `attach` 附着到它。每条连接查询 `env.list` 核对空间。慢动作由 MCP 发起，桌面负责选行及输入。此例覆盖这一方向的并发。

1. 桌面选中芦苇桌旗。甲、乙分别按初始修订估算松针围巾和潮汐门帘。默认两条回调各等五秒。加 `--cpu` 后，甲的回调会在单线程持续计算至少五秒，每批扫描 0 至 10% 的 1,001 个余量，复核最大裁长。乙仍等待五秒。
2. 两个回调均发出开始标记后，丙反转整张表并将茶巾改为 43 cm。丁读回新顺序和值。丙仍用初始修订按稳定键把门帘成品长改成 250 cm。
3. 桌面在重排后给桌旗输入 175 cm。丁在两次回调结束前读到修订 4，并确认两条估算仍未提交。
4. 围巾裁长成为 206 cm。门帘旧估算报 `StaleInput`，路径为 `/runs/@tide/length`，裁长仍为 0。桌面保持桌旗选中。落盘与桌面修订均为 5。桌面退出后重新打开环境，核对顺序、数值和投影。

两轮证据分别在任务验收目录的 `sleep/` 和 `cpu/`。查看 `flax.json`、`during.png`、`end.png`。每行数值依次为成品长和单根裁长。回调在插件内用 stderr 标记等待或复核开始及返回前的时间。报告中 `wallNs` 与各读写时刻共用单调时钟，`threadNs` 只计当前线程消耗的 CPU 时间，均以纳秒计。比较 `sawGuiNs` 与两条 `end.wallNs` 即可判断第三方何时看见桌面提交。读回时刻包含桌面脚本为等连接而预留的 1.8 秒，不能当作编辑耗时。

## SDK 使用记录

SDK 的 `Execution.md`、`Objects.md`、`Automation.md` 和 `client.py` 足够完成这个用例。自动化脚本有 `live` 和 `targets`，目前在公开文档中未找到按外部事件继续执行的步骤。脚本用 `targets` 文件出现作为桌面就绪信号，并通过回调时间戳与读回的实际内容复核先后。若运行机负载过大，先核对回调开始是否已晚于桌面输入，再判断是否存在阻塞。未遇到打包或接口阻断。
