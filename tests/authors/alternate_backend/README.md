# 把提综表换成反向排列

一个织机样例只替换最底层的 `loom.lifts`。上面的 `loom.draft`、`loom.swatch`、`loom.cloth` 使用另一位作者交付的原始 CTI，复验时不需要这三个包的源码。

公开函数为 `export fn loom_lift(raw: *ct.CT, pick: u32) i32`，使用 C 调用约定。调用者用 `linked("loom.lifts")` 取得底包的上下文，`pick` 是从零开始的纬线号。函数返回要提升的综号，越界、取消或调用失败时返回 -1。

| 纬线号 | 0 | 1 | 2 | 3 | 4 | 5 | 6 | 7 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 原表 A | 0 | 2 | 4 | 6 | 1 | 3 | 5 | 7 |
| 反向表 B | 7 | 5 | 3 | 1 | 6 | 4 | 2 | 0 |

例如合成 `loom.cloth` 默认取第 2 号纬线。A 提第 4 号综，B 提第 3 号综。顶层用整数的对应位表示提升哪一综，`mask = 1 << lift`，所以输出从 16 变为 8。

B 的八个字节由一个只读运行实例持有。用 `ct.Pool` 验证联合编译后仍能按实际提供者复用、计量和释放实例。表很小，这个试验没有比较查表和直接计算的速度。只有预算拒绝时才直接计算同一个值。独立的 `probe` 还会传入 8 和 4294967295，这两个值在合成表单里无法输入。

## 复验

`--release` 指向同一批冻结的 SDK、签名应用和服务包所在目录。打包使用 Zig 0.17.1 和 Python 3.9 或更新版本。独立探针只装 MCP 服务。桌面复验请求 `gui` 和 `mcp`，SDK 从 `Plugins` 安装 `ct.timeline`、`ct.ui.schema`、`ct.ui.canvas`、`ct.gui` 与 `ct.mcp`。这些服务只用于接入，作品中的包版本表恰好四项。

`--packages` 指向原作者的交接目录。底层必须有完整的 `loom.lifts/` 文件夹，内含 `loom.lifts.cti`、`files/order.txt` 与 `package.json`。上面三层是同目录的 `loom.draft.cti`、`loom.swatch.cti`、`loom.cloth.cti`。每层只声明直接下层。`loom.draft` 与 `loom.lifts` 联合编译，`loom.swatch` 动态调用 `loom.draft`，`loom.cloth` 与 `loom.swatch` 联合编译。B 单独安装一个 CTI，无附件。每轮直接读取原作者的交付包。

在仓库根目录执行，`task` 取本轮已登记的任务名。

```sh
python3 -B tools/dev_task.py run "$task" -- python3 -B tests/authors/alternate_backend/check.py \
  --release "$release" --packages "$packages"
```

可加 `--record` 和一个字母数字组成的子目录名，分别保留多次验证。

探针在 SDK 模拟器和签名程序中都测 0、7、8 字节三组预算。0 字节时宿主在创建前拒绝，计入 `rejected`。B 不设置预算预估值，7 字节时会进入构造函数，分配 8 字节失败后计入 `failures`。两次都应收到 `.budget` 并算出正确结果。8 字节时创建一次，后七次命中。越界的两次调用都不会申请实例。

四层验证用另一个空用户，安装 A 和上面三层，在临时空间中创建合成。接着只安装 B，在新环境中创建同样的合成。旧空间仍然使用 A。两边交错观察，逐项比较所有纬线的实际结果。每次传入 `stats=true`，确认发生了计算，再查实例计数。关闭旧空间后只卸载 A，检查 B 仍能复用。对 B 分别请求收缩、严重压力清理和普通清理，检查下一次借用或重建。

签名桌面离屏打开 B 环境，编辑 CUT 将 `pick` 改为 6。脚本用 SDK 的 `Pause` 在提交后同步，MCP 挂接正在运行的桌面，核对修订、值和投影。退出桌面后新进程再次读取同一作品，再把实例预算设为零重复检查。

`$CUTRANS_PROOF_DIR/result.json` 记录复验读数。`fileSHA256` 是整个 CTI 的 SHA-256，`digest` 是安装时核对的包版本摘要。A 的底包以含附件的 `package.json` 的 `digest` 为准，其余无附件包使用 CTI 内的 `sha256`。脚本还逐字节比较安装目录中的实际 CTI 和交付文件。`swap.coexisting` 列出的运行实例摘要还包含每一层的传递依赖。替换底包会让四层的实例摘要都改变，上层三个 CTI 的文件与安装摘要保持原值。所有环境、用户与编译出的临时包随临时目录清理。
