# 一份 Zig 计算库供四个目标使用

如果代码只用调用者传入的数字和缓冲区计算结果，可以用 `portable64` 打一次包。macOS ARM64、Linux ARM64、Linux x86-64 和 Windows x64 的调用者依赖同一个 CTI。合成、编辑器和系统服务按各自的[目标平台](Platforms.md)打包。这里说的通用性限于位码和调用约定，各端仍需相应的宿主与编译后端。

## 先跑通一次

在公开 SDK 目录中执行。使用 Zig 0.17.1 及其内置的 LLVM 22.1.8。

```sh
out="$(mktemp -d)"
python3 -B pack.py example/demo.scale "$out/demo.scale.cti" --target portable64
python3 -B pack.py example/demo.dial "$out/demo.dial.cti" --lib example/demo.scale
python3 -B mock.py example/demo.dial --lib example/demo.scale --request '{"unit":"percent"}'
```

[demo.scale](../example/demo.scale/plugin.zig) 导出 `dial_scale(a: f64, b: f64) f64`。[demo.dial](../example/demo.dial/plugin.zig) 用同样签名的 `extern fn` 调它，清单的 `requires` 和 `link` 都列出 `demo.scale`。默认参数 0.25 乘 100，模拟器应返回读数 25。先安装库，再安装调用方。多个平台的位码需要放在同一个分发目录中时，见[按需提取](Bundles.md)。

`demo.scale/build.json` 写了 `{"target":"portable64"}`，省略 `--target` 或指定 `--target native` 时，打包器和模拟器都会采用这个设置。明确指定 `--target x86_64-linux-gnu` 等平台时，按该平台重新编译。没有指定默认目标时用本机平台。`build.json` 只参与构建，清单仍写整数 `"abi":49`。

## 如何传入一组样本

新建 `gain/plugin.json`。

```json
{"abi":49,"name":"example.gain","title":"样本增益"}
```

在同目录写 `plugin.zig`。

```zig
export fn portable_gain(samples: [*]f32, count: u64, gain: f32) void {
    for (samples[0..count]) |*sample| sample.* *= gain;
}
```

用 `python3 -B pack.py gain "$out/example.gain.cti" --target portable64` 打包。调用方传入可写的连续缓冲区和元素个数。传入三个样本 `[1, 2, 3]` 和增益 `0.25`，原缓冲区变为 `[0.25, 0.5, 0.75]`。指针只在这次调用内有效，长度、对齐、可写性和非空条件由调用方保证。不要用字节数代替元素个数。

- 在 `plugin.zig` 用 `export fn` 或 `pub export fn` 直接写出 C 调用约定的签名。函数名使用 ASCII 字母、数字和下划线，首字符不能是数字。宿主的 `ct_render`、`ct_service` 等保留入口不可用作库函数。
- 参数和返回值用 `i32`、`u32`、`i64`、`u64`、`f32`、`f64`，也可用指向这些类型或 `i8/u8/i16/u16` 的 `*T`、`[*]T` 及其 `const`、可空形式。没有返回值写 `void`。写清类型，避免别名、`usize`、`c_long`、布尔、切片、指向函数的指针、可变参数、向量或按值传递结构体。某些平台会把小结构体折成整数，另一些平台会悄悄加一个返回地址，看到位码里只有整数或指针仍不能据此推断源接口可以跨平台。
- 库里可以用 Zig 的循环、切片、栈上数组、私有只读常量、内部函数及 `std` 中满足条件的计算代码。共享源码可用 `build.json` 的 `"modules":{"shared":"../common.zig"}` 和 `@import("shared")`。不能假定当前 CPU、操作系统或 C 运行库，不能根据编译目标选择算法。需要系统 API、回调、内联汇编、原子操作、全局可写状态、外部链接、`@import("cutrans")` 或平台桥接时，请改用普通目标包。
- 允许的 LLVM 内置运算包括浮点 `fabs/sqrt/sin/cos/floor/ceil/trunc/round/fma/fmuladd/minnum/maxnum/minimum/maximum`，整数 `abs/smin/smax/umin/umax/ctlz/cttz/ctpop/bswap/bitreverse/fshl/fshr`，以及 `assume`、`lifetime.start/end`、`memcpy/memmove/memset`。以[打包器检查](../tools/portable.py)和宿主对实际位码的验证为准。调用三角函数等操作时，接收端的编译器可能用本机数学库实现。验证精度时要给出容差，避免假设所有系统最后一位都相同。

## 位码怎么辨认

Zig 在固定的 `riscv64-freestanding` 基线上编译这段纯计算代码，不引入系统头或平台服务。LLVM 的组装器要求认识目标架构，所以这里用一个没有操作系统的目标承载位码。打包器检查源码导出与实际函数签名，去除承载目标的寄存器扩展约定、CPU 属性、ABI 标记和优化元数据。生成物同时满足以下三项。

```llvm
target datalayout = "e-m:e-p:64:64-i64:64-i128:128-n32:64-S128"
target triple = "riscv64-unknown-none"
!llvm.module.flags = !{!0}
!0 = !{i32 1, !"cutrans.portable64", i32 49}
```

数据布局规定小端、64 位指针和标量对齐。模块只有这一个标志。宿主还会验证实际类型、可调用函数、属性及每条指令，验证通过后才按照接收端的布局生成本机代码。普通平台位码保持原目标。单独改写目标字符串、只给 RISC-V 位码加标志或只改文件名均无法替代检查。检查解决接口与可移植性问题，不能证明作者的指针运算永远不会越界。
