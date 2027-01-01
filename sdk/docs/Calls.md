# 公共库调用与替换

同一个求值任务可以经过多个包。参数、投影读取、取消、进度和临时内存属于任务。解析下一层依赖、访问附件和确定实例归属时，先看当前正在执行的包。一个包只声明它实际使用的直接依赖。安装时由依赖解析器递归收齐各包。

例如朗读器调用语音库，语音库再调用推理库。朗读器的清单只需要声明语音库这条边。运行时让语音库拿自己的上下文接着往下走。朗读器无法据此直接调用推理库。

## 在一个地方声明函数

提供者与调用者共用一个 Zig 模块。比如把下面的代码保存为 `table.zig`，在两边的 `build.json` 里都写 `{"modules":{"table":"../table.zig"}}`。模块只含公开声明，可以和 CTI 一起交给别的作者。打包和模拟时仍用 `--lib` 指定依赖。

```zig
const ct = @import("cutrans");
pub const Square = ct.Function("demo.math", "square",
    fn (*ct.CT, u8) callconv(.c) u32);
pub const Scale = ct.Function("demo.math", "scale",
    fn (u32, u32) callconv(.c) u32);
```

第一个字符串是直接依赖的包名，第二个是公开符号名。第三项写完整的 C 调用原型。首参恰好是 `*ct.CT` 时，SDK 会自动传入目标包的本次上下文。调用者只填余下的实参。其他函数按不带上下文的纯计算入口调用。参数个数固定，返回类型可以是 `void`。

提供方在 `plugin.zig` 中导出两个实现。编译时 `implement` 核对原型，用声明中的符号名导出，所以实现函数可以用自己的名字。

```zig
const ct = @import("cutrans");
const table = @import("table");

comptime {
    table.Square.implement(&calculate);
    table.Scale.implement(&multiply);
}

fn calculate(raw: *ct.CT, index: u8) callconv(.c) u32 {
    const c = ct.Call{ .raw = raw };
    if (c.cancelled()) return 0;
    return @as(u32, index) * index;
}

fn multiply(x: u32, factor: u32) callconv(.c) u32 {
    return x * factor;
}
```

## 动态入口

调用方把 `demo.math` 列入 `requires`，用 `const table = @import("table");` 导入相同声明。在本次调用内可以查找一次，随后对不同参数反复使用。

```zig
const square = table.Square.dynamic(c) orelse return c.fail("square unavailable");
const result = square.invoke(.{13});
```

`result` 的类型是 `u32`。动态查找也支持纯计算函数，如 `table.Scale.dynamic(c)`。查找失败返回 `null`，与成功找到入口后函数自己返回的空值或错误码分开处理。

底层 Zig 接口是 `c.bind("demo.math", "square")` 和 `Binding.invoke`。C 使用 `CT *bound = NULL`，再通过 `c->symbol(c, "demo.math", "square", &bound)` 获取地址。检查成功后，按公开原型把 `bound` 传给需要上下文的函数。符号地址本身没有类型信息。两边若各自手写不同的声明，编译器无法跨 CTI 发现差异。更换原型时应同步更新双方使用的声明和包。

## 联合编译

要让编译器跨包优化，除了 `requires`，还要将直接依赖列进 `link`。调用方用同一声明换成下面的写法。SDK 自动声明外部符号，联合编译时保留对它的直接调用。

```zig
const square = table.Square.linked(c) orelse return c.fail("missing link");
const scaled = table.Scale.pure(.{ square.invoke(.{13}), 2 });
```

`linked(c)` 自动按 `demo.math` 取得该层身份，`pure` 直接调用不需要上下文的联合入口，不查运行时。对需要 `*ct.CT` 的函数用 `pure`，或在 `invoke` 的参数里多传一个上层 `raw`，均会在编译时报错。`portable64` 库自身仍按[公共计算库](Portable.md)写独立的 `export fn`，面向具体平台的使用者可以按相同原型使用 `pure`。

直接使用 `extern fn` 或 C 接口时，仍须通过 `c.linked("demo.math")` 或 `c->linked(c,"demo.math")` 取目标包的上下文。多个包即使内联到同一个机器码镜像，调用身份仍按每条直接依赖确定。不能把上层 CT 原样转传给依赖库。宿主无法从内联后的机器指令猜出当前包名。

## 调用本次选中的实现

[动作按能力选择提供者](Capabilities.md)时，声明的第一个字符串写格式名，第二个字符串写格式所约定的入口名。调用时用 `selected`。同一动作的不同选择可以落到不同的实现包。例如[语音合成](Speech.md)使用下面的声明和调用方式。

```zig
const Synthesize = ct.Function("ct.speech.synthesis", "ct_synthesize",
    fn (*ct.CT, ct.Value, ct.Value) callconv(.c) ct.Value);
const synth = Synthesize.selected(c) orelse return c.fail("synthesis unavailable");
return synth.invoke(.{ request, options });
```

`selected(c)` 只接受上面这一种原型，具体输入和返回值由接口约定。宿主按本次动作实际选择的提供者绑定入口和上下文。底层调用为 `c.bind("@ct.speech.synthesis", "ct_synthesize")`。不要缓存上次选择得到的函数地址或改用某个默认包重试。

## 怎样判断上游是否受影响

用 `--lib` 提供全部相关包可以在打包时核对完整依赖图。只取得直接依赖时，检查结果可能有 `incomplete`。按提示识别缺失的间接依赖，将它提供给检查器即可。不要为了消除提示改写上层清单。安装和执行仍须满足全部依赖。

| 核对目标 | 应读哪个值 | 只换底层附件后 |
| --- | --- | --- |
| 上层分发文件是否原样复用 | 上层 .cti 的完整字节或其 SHA-256 | 不变 |
| 当前环境选定了哪份包 | 包和附件共同确定的安装摘要 | 底包的安装摘要改变，上层包自身的安装摘要不变 |
| 缓存中的实例能否复用 | 固定同一借用键，再用 `runtime.resources` 传 `{"instances":"all"}` 核对提供包、依赖闭包摘要、kind、模式及创建与命中的增量 | 底包和依赖它的提供者各自使用新的依赖摘要 |
| 机器码能否复用 | 机器码使用的位码、目标及联合编译输入 | 位码等编译输入不变时可以复用 |

借用键可以含有插件私有的二进制数据，运行时报告不展示原始键。已打开的环境保持其选定版本。安装同名新包后，用选择新版本的另一环境对照，不会默默切换正在编辑的作品。卸载时先关闭仍使用该版本的空间。

## 生命周期

绑定、入口地址和临时值只在本次调用内有效。输出分块重置后重新绑定。后台工作按[异步交付](Delivery.md)保留指定的对象。不要在实例中保存 CT 或临时分配器。构造实例时使用实例分配器，默认以当前包为提供者。承载析构代码的镜像需要保留到最后一次释放，多个入口对同一库的访问可以共享实例。

注册实例的库负责提供析构和收缩函数。使用当前镜像内的函数，或由这个镜像保留的依赖函数。不能把某个调用者临时传来的函数地址当成库自己的长期回调。调用者退出后，库的实例可能还在被别人使用。

切换调用身份会沿用这次入口已有的能力。求值入口可以按当前包取得附件。服务入口 `ct_service` 没有求值器的附件读取回调，调用库也不会为它补出这个回调。

替换保持相同包名和公开约定的底层实现时，上游 CTI 字节不变。运行时重新解析当前依赖，按内容区分实例及联合优化后的本机镜像。对照测试应保留上层包摘要、替换前后同一请求的结果和回收读数。若公开函数原型发生改变，需要同步更新直接使用该原型的包。

离线验证可从[按调用包验证依赖](Mock.md#按调用包验证依赖)开始。实例借用的返回状态和释放次序见[运行实例](Instances.md)。
