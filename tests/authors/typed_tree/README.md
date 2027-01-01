# 四层整数计算库

从仓库根目录在已登记的托管任务中运行。传入含同批 SDK、应用和 Plugins 的冻结目录。测试用 Python 3.9 以上版本、Zig 0.17.1 和 macOS ARM64 的 `otool`。

```sh
python3 -B tools/dev_task.py run "$task" -- python3 -B tests/authors/typed_tree/verify.py --release "$d"
```

每个包只声明下一层。公开函数原型集中在 [functions.zig](functions.zig)。合成 `typed.panel` 动态调用 `typed.mix`，后者联合编译并调用 `typed.bias`，两次调用都由 SDK 传入目标包的上下文。三层都从自己包里读 `files/weight`，借用同一种类的实例。偏移层对同一个 `portable64` 函数分别动态调用和直接调用，结果不同就报错。

令 `x = (input + 2 + phase) × 3`。固定作品输入 4、请求 phase 为 1 时，x 为 21。

| 新环境选用的包 | 返回值 | 期望读数 |
| --- | --- | ---: |
| 原包 | x² + 5 | 446 |
| 只把偏移附件从 5 换成 7 | x² + 7 | 448 |
| 继续只替换最底层函数 | x × (x + 1) + 7 | 469 |

脚本先保存 21 份插件输入的 SHA-256，运行 SDK 模拟器，再在空用户中按顺序安装。每次换包都重新核对旧环境和新环境的输出、安装收据、原始 CTI、实例提供包、依赖摘要及命中增量。卸载旧版后复测回收和冷算。带包导出到另一空用户，桌面以默认 phase 0 提交输入 6，MCP 读回 607 后改成 9，窗口和新进程均应读到 1129。

`$CUTRANS_PROOF_DIR` 下保留 `author-sha256.json`、`result.json` 和桌面截图 `gui.png`、`updated.png`。报告中 `beforeLink` 是偏移层 CTI 的 LLVM 调用，`versions.*.native` 是应用为本例生成的联合镜像片段。动态分支依次查找、调用函数指针，直接分支内联成乘法或乘加，随后比较两份数值。指令断言针对这批工具和 Apple 芯片。未在其他处理器或操作系统执行，也未测量速度收益。
