# Cutrans 0.49 · Zig、目标与分发约定

作者先读 [Zig 入门](../Claude.md)。业务入口是 plugin.zig，导入 cutrans。跨语言的入口和回调采用 C 调用约定，使用明确位宽、指针和不透明值。可执行入口定义见 [Cutrans.h](../api/Cutrans.h)，ABI 为整数 49。现阶段支持的公共数据模型是 64 位小端，不承诺跨目标共用原生结构体的内存映像。合成仍以逻辑 Schema 和一个投影为准。

## 交付单位

- 没有可执行入口、只提供格式声明的包无需位码。
- 纯计算库满足[公共位码](Portable.md)约束时选择 `--target portable64`。同一份库可以被不同系统上的调用方按名依赖。运行时验证后，按本机的数据布局和指令集生成代码。指针只在调用内借用。平台 API、具体的 CPU 指令、平台特定的类型和按值聚合参数不进入这种库。
- 一般编辑器、使用系统库的实现及任意不满足约束的包，针对对应的目标生成位码。使用 `--target aarch64-macos`、`aarch64-linux-gnu`、`x86_64-linux-gnu` 或 `x86_64-windows-msvc` 明确选择。编译器支持某个目标并不意味着该平台已经发布完整桌面。
- 公共算法通过 requires 与 link 共享。原生入口按需引用公共库。系统服务通过 uses 和 services 查找实际提供者。跨平台传递作品时不得将界面、设备选择或后端缓存写入合成。不同实现若能改变创作内容，应保留具体包依赖。分发时，每个目标只取其需要的内容，公共库以同一内容摘要去重。

## 作者目录

每个包只有一个业务入口。可选 build.json 在构建期生效。target 选择默认目标，modules 将 @import 用到的模块名映射到以包目录为基准的 Zig 源文件，例如 `{"modules":{"shared":"../common.zig"}}`。纯函数库可用 `{"target":"portable64"}`。此文件不写入作品。

需要 Apple 平台接口时，优先用独立 Zig 模块声明系统函数。必须使用 C 或 Objective-C 时，允许 Zig 入口在 build.json 里声明 `{"bridge":"platform/apple.m"}` 或单个 .c 文件。桥接通过 extern fn 使用，平台系统库列在清单 frameworks。混合编译机另需对应系统 SDK 和 LLVM 22.1.8 的 llvm-link，可用 CUTRANS_LLVM_LINK 指向它。交付包仍只含一份合并后的目标位码。未声明桥接的普通 Zig 包不需要 llvm-link。不要把平台对象或所有权放进公共投影。

## 编辑与资源

[编辑器](Editor.md)可通过 [观察](Automation.md)报告图内目标。目标属于本次画面的坐标和状态。纯观察不应抢占已有手势。视图就绪与作品修订各自独立。布局服务只对可用区域求值。共享资源区分 CPU 读取、设备等待和所有权，遵循 [交付](Delivery.md)。accessHint 仅用于估计读头复用机会，不改内容、请求时刻、回调或缓存键。见[播放](Prefetch.md)。
