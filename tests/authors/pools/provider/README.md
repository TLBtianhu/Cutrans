# 两个合成共用一份玻璃色表

从发行目录只取公开 SDK、签名程序和已打包的 GUI、MCP 服务。在一个已登记且空闲的托管任务中，从仓库根运行以下命令。将 `task` 设成自己的任务名。

```sh
d="$PWD/out/releases/Cutrans 0.49 · 构建 116"
python3 -B tools/dev_task.py run "$task" -- python3 -B tests/authors/pools/provider/verify.py "$d"
```

复验需要可以运行桌面程序的 macOS 用户会话。脚本在临时目录编译六个包并安装到空用户。卸载、装回只针对这次建的用户。退出后仅保留任务凭据目录的 `report.json` 和两张实例明细截图。按 `host`、`desktop` 核对两份可执行文件的 SHA-256。

## 借用约定

`glass.sheet` 用 `ct.Pool` 构造只读的 256×256 RGBA8 色表，链接 `glass.curve` 完成亮度映射。两个消费者分别用直角坐标画渐变、用半径平方画同心纹。它们只链接 `glass.sheet`，各自读取逻辑字段，调用 `sheet_open` 后用 `defer sheet_close` 归还。行优先，每格四字节，索引为 `4 × (256v + u)`，u、v 取 0 至 255。指针仅在本次借用期有效。没有实例额度时，同一构造算法使用调用分配器，归还时释放临时字节。

提供者指定 `kind=rgba-sheet/1`，键为一字节色调。交换红蓝的 `mirror` 是同名提供包的另一份位码，`square` 是同名亮度库的另一份位码。它们都沿用原键，因此可单独检查依赖版本隔离。测试专用请求 `holdMs` 只在取得色表后延长读取窗口，默认 0，上限 2 秒。它不进入作品或借用键。

## 如何核对

- `mcp.cold`、`hit` 和 `keyed` 记录第一次创建、另一个消费者复用及改色再还原。每次取图用 `stats=True` 强制进入合成计算，再按独立 Python 公式逐字节核对。
- `mcp.concurrent` 用两条连接分别取图，第三条连接查询和回收。两份借用、一份借用都只占 262,160 B，包含 262,144 B 像素和 16 B Zig 切片。最后归还后才可回收一项。这个数字表示分配器的请求量，进程占用另计。
- `mcp.budget0` 和 `budget262159` 都生成相同图像。两种情况借用都返回 `.budget`。零预算在构造前增加 `rejected`。预算差 1 B 时，切片分配成功，像素分配失败，`failures` 和 `allocationDenied` 各增加一次。两份临时色表从 524,288 B 降至 262,144 B，再降至 0。
- `mcp.versions` 在三个环境同时验证原版、换提供包、仅再换亮度依赖，检查旧版像素不变。按完整安装摘要先移除并恢复新版亮度库，再移除并恢复新版色表。前者只移除一份闲置实例，后者移除两份。
- `gui` 用签名桌面离屏窗口重开原版和新版，分别运行浅色及窄窗深色。通过 `frame.watch` 和 `frame.get` 取得四张桌面实际原图逐像素核对。切到实例明细，核对条目和摘要，点击清理闲置并检查同一进程的字节数及作品修订。没有测量交互帧率或显存。

## 作者实际遇到的问题

1. 两个消费者都用 `c.linked("glass.sheet")`，把同一次绑定的上下文传给 `sheet_open` 和 `sheet_close`。这样两边的实例都归色表库。跨包取出的票据只交给库归还，消费者不必区分临时分配和实例。
2. `runtime.resources.entries[].digest` 含依赖，与 `library.packages[].digest` 的安装包摘要不同。旧版和新版共存时，先在三个环境依次取图，用新增条目定位实例。卸载时另按 `library` 的包名、版本和使用环境取得完整摘要。若实例明细同时暴露提供包的安装摘要，追查版本会少一步。
3. 借用返回空时先检查 `status`。单看 `rejected` 会漏掉构造过程的预算不足。复验故意只少给 1 B，同时看 `failures`、`scratch.bytes` 和输出像素，才能区分两条路径。
4. 单看任务页的 256.0 KiB 无法分辨额外的 16 B。精确计量需要读 `runtime.resources`。窗口脚本先在每一层查 `targets`，才找到 `tab/tasks → runtime/resources → runtime/instances → runtime/trim`。如在 SDK 自动化说明中列出这条路径，初次核对会更方便。
