# 独立作者验收 · 温室水量

`author.garden` 只用公开 SDK 构建。两个同名花坛的稳定键是 `west` 和 `east`，水量分别为 35% 和 85%。画布高度显示水量，边框高亮当前花坛。逻辑投影只返回按键索引的水量。

编辑器声明 `"focus":"bed"`，由 `bed` 的 `target="/beds"` 指明共享选择的数组。每个花坛里都有键为 `seed` 的植株。西侧是紫苏，东侧是薄荷。另有两个花盆使用和花坛相同的键。切换花坛时必须清空原植株，同时保留格线开关与花盆选择。这样可以分辨同名、同键以及选中对象换位三种情况。

## 复验

在仓库根使用一个新任务名。把最后一个参数指向同时包含 `SDK`、签名应用与可安装服务目录 `Plugins` 的交付目录。

```sh
python3 -B tools/dev_task.py list
python3 -B tools/dev_task.py space
python3 -B tools/dev_task.py start garden-recheck
python3 -B tools/dev_task.py run garden-recheck -- python3 -B tests/authors/shared_selection/check.py 'out/releases/Cutrans 0.46 · 构建 109'
```

脚本用交付目录的 `pack.py` 做声明校验并打包，从空用户仅装 MCP 服务和作者自己的 CTI。两条 MCP 连接挂接同一个 `serve`。Alice 与 Bob 的 `viewId` 都是 `garden`，由观察者名隔离。Bob 另挂 Alice 的视图，从第二条连接操作共享选择。测试数据、安装包和用户目录在任务的临时目录内自动清理。

- `view` 设置、`view.update` 改选、自绘指针松手后，交叉核对 `state.view.settings`、`view.attach` 和编辑图 `targets` 中的高亮。通用选择通过 MCP 读取和修改，未启动桌面窗口。
- 直接带原植株键切换花坛应收到 `RebindRequired`。通过共享选择切换时，植株字段清空，候选应为新花坛的 `seed` 与 `east_2`。切换到另一个数组的同键花盆不得改选花坛。
- Bob 重排花坛后，Alice 依据重新观察得到的目标矩形按下西侧花坛，拖到东侧。取消时恢复原选择，松手时按下的对象成为主选。检查手势期间另一连接看到的已确认状态及 Bob 自己的独立选择。
- 单纯选择不增加作品修订。一次撤销恢复花坛原顺序。多选两个花坛后删除其中一行，整组应取消选择。再次传入消失的键会收到 `PathNotFound`。撤销删除并保存后，重启进程复核逻辑、水量和视图默认值。

成功时退出码为 0，任务验收资料的 `garden-交付目录名.json` 中 `failures` 为空。报告保留程序、插件源和安装包的 SHA-256、各步骤的选择与修订。重跑时可用同一任务名，完成后由集成方按项目任务约定统一验收与回收。
