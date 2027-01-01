# 独立模拟 Zig 插件

将 SDK 目录复制到工作区，按 [README](../README.md) 配好 Python 3.9 以上版本和 Zig 0.17.1。在 SDK 根目录运行下面的命令。模拟器不连接 Cutrans，不安装包，也不打开创作环境。

[模拟器](../mock.py) 调用同一份 [打包器](../pack.py) 生成 LLVM 位码，用 Zig 将当前包和 `link` 中逐层声明的库链接成临时动态库。Python 模拟 [ABI 49 回调表](../api/Cutrans.h)，真正执行插件入口。用 `--lib` 指定每个依赖的源码目录，可以重复传入。每个包按自己的清单访问直接依赖。`build.json` 指定 `portable64` 时会实际编译这份[公共位码](Portable.md)，随后在本机链接。

仅在模拟使用系统框架的 macOS 插件时，额外提供 [macOS SDK](Spec.md#可选的-macos-实现)。`plugin.m` 与普通 C 入口使用同一张回调表。

## 只检查清单和布局

先保留 SDK 中完整的 `validator/` 目录。下面的命令用 Zig 在本机编译、运行检查器，不编译插件，也不写入安装包。检查器与宿主安装使用同一份 Zig 声明规则。常规打包和模拟都会在编译插件前自动运行这一步。

```sh
python3 -B pack.py example/demo.dial --check
python3 -B pack.py example/demo.dial --check --lib example/demo.scale
```

第一条的 JSON 结果为 `status: "incomplete"`，`missing` 列出哪一个包依赖 `demo.scale`，标准错误同时提示 `MissingDependency`。仍会检查本包内的字段路径、控件类型和上下限、动作参数、画布归属及高度。第二条补足依赖后得到 `status: "checked"`。两者都以 0 退出。自动化需要全部声明时，应检查 `status`。非法声明会以非零状态退出，诊断包含包名、出错位置和错误名。例如 `ui.children[1].path (/tracks/0)` 后的 `InvalidUiRow` 表示带身份的数组不能按下标寻址。

可重复传入 `--lib` 来检查直接和间接依赖。外部编辑器的 `local`  会对照目标包的公开声明。未提供目标时仍能检查表单内部的选择字段和父子关系，待提供目标后才能核对目标字段确实存在。普通打包也接受 `--lib`，只把待交付的那个包写入 `.cti`。

只有编译好的依赖库时，`pack.py` 的 `--lib` 可以直接指向它的 `.cti` 文件。打包器核对归档结构、内容摘要、位码、清单与链接条件，构建时还会核对目标平台。`--check` 只检查输入，不选择输出平台。安装时还需要提供者的完整包和附件。模拟执行需要源码目录，只有成品库时请通过已安装该库的宿主实际运行。缺少依赖的声明时可先打包，但真正链接或调用需要相关实现。即使声明已齐全，仍需在目标平台验证位码、入口和运行结果。

## 试跑刻度盘

```sh
python3 -B mock.py example/demo.dial --lib example/demo.scale --request '{"unit":"percent"}'
python3 -B mock.py example/demo.dial --lib example/demo.scale --action set --args '{"value":0.55}'
python3 -B mock.py example/demo.dial --lib example/demo.scale --action set --args '{"value":1.1}'
```

第一条执行 `ct_render`，默认 `fraction` 为 0.25，换算后的 `reading` 为 25。第二条执行 `ct_action`，返回新的完整逻辑 `{"amount":0.55}`。第三条故意超出 0 到 1 的范围，应报出 `args/value`，退出码为 1。每次启动都独立，下一次可用 `--values '{"amount":0.55}'` 显式传入结果。

```sh
python3 -B mock.py example/demo.dial --lib example/demo.scale --play --request '{"width":8,"height":1}'
python3 -B mock.py example/demo.dial --lib example/demo.scale --draw --request '{"width":8,"height":1}'
```

刻度盘的投影只声明了 `unit`。模拟器和宿主一样，按[格式请求](Observation.md)给 `ct_render` 传入 `{"unit":"fraction"}`。播放器和编辑器输出图像，才会收到这次指定的宽度 8、高度 1。如果投影格式或上游格式由其他包声明，请用 `--lib` 提供相应格式包。模拟读取上游的 `reads[].request` 按接收方的声明筛选和补齐。

播放器先渲染再调用 `ct_play`。前两列为青色，后六列为深色，共 32 字节，SHA-256 以 `71565b0a` 开头。编辑器执行 `ct_draw`，按需读取同一投影，回复包含 `"preview":true`。它将第 5 列画成中线，摘要以 `80e102ce` 开头。加上 `--view '{"guides":false}'` 后，两份摘要应相同。

```sh
python3 -B mock.py example/demo.dial --lib example/demo.scale \
  --request '{"width":200,"height":16}' \
  --interact '[{"phase":"down","x":40,"y":2},{"phase":"drag","x":120,"y":2},{"phase":"up","x":160,"y":2}]'
```

手势从按下时保存的宽度 200 计算位置。抬起的横坐标 160 对应 `result.values.amount` 为 0.8。最后一个事件改成 `{"phase":"cancel"}`，逻辑回到 0.25。

如果编辑器在 `--draw` 时交付了[绘图区](Geometry.md)，把回复中的 `plot` 原样作为 `--plot` 参数交给 `--interact`，例如 `--plot '{"x":8,"y":0,"w":184,"h":4,"mapping":"linear","a":0,"b":1}'`。沿用同样的 `--request`、`--view` 和逻辑。模拟器会检查绘图区并将它放进这笔手势的每个 `event.plot`。省略时模拟未发布绘图区的情况。真实运行时从按下所用观察取得该值。

必须在画布内按下。画外拖动忽略，画外抬起使用最后一个有效画内坐标及笔压。压力范围为 0 到 1。可以把上例的最后一个点换成画外坐标来核对结果。

有 [bindings](Editor.md) 的编辑器用 `--lib` 提供状态类型包，用 `--view` 给绑定字段传初值。回调只交回私有设置时，模拟器保留绑定字段。若 `up` 交回 `position`，可从 `result.position` 查看对应的导航位置。取消手势不返回新位置。模拟器一次运行只处理一个编辑器，跨窗口共享同一实例请在真实运行时核对。

要给 `--draw` 或 `--interact` 指定当前位置，可另加 `--position '{"column":3}'`。省略时使用空对象。回调从 `c.request().position` 读取这份快照。位置和界面倍率都不会传给 `preview` 触发的 `ct_render`。观察另一个采样点时，按投影格式在 `--request` 指定采样条件即可。

需要测试编辑时的静音或独听，见[只让当前视图静音](Editor.md#只让当前视图静音)。对声明 `presentation.monitor:true` 的编辑器，`--draw --request '{"signal":"audio","frames":8}'` 会直接检查 `result` 是否为音频值。此时 `position` 为空对象。普通音画观察的声音则在 `result.audio`。两者在相同采样窗口应给出相同的 PCM 摘要。连续监听和视图更新另用[实际运行时](Runtime.md#按视图试听)复核。

## 单独验证服务

将以下两段分别保存为工作目录的 `echo/plugin.json` 和 `echo/plugin.zig`。服务只需声明自己提供的名称，函数从 `c.request()` 中取本次选中的名称。这个例子让同一个包提供两种操作。

```json
{"abi":49,"name":"demo.tools","title":"服务演示","services":["demo.echo","demo.which"]}
```

```zig
const ct = @import("cutrans");

export fn ct_service(raw: *ct.CT, input: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const name = c.get(c.request(), "service");
    return if (ct.equal(c.text(name) orelse return null, "demo.echo")) input else name;
}
```

在工作目录运行以下命令，假定 SDK 在 `SDK/`。

```sh
python3 -B SDK/mock.py echo --service demo.echo --input '{"label":"第一轨","index":0}'
python3 -B SDK/mock.py echo --service demo.which --input '[]'
```

第一条调用的 `result` 应与输入相同，第二条为 `"demo.which"`。模拟器直接调用本包的 `ct_service`。输入输出都使用 JSON，其中 `$file` 也是普通字段。缓冲区和设备资源不能放进返回值。涉及多个提供者的发现、选择和卸载时，请用同一构建的宿主复验 `service.list` 和 `service.call`。

需要核对 C ABI 时，等价的 `plugin.c` 如下。一个包只保留一种入口文件。

```c
#include "Cutrans.h"
#include <string.h>
CTV ct_service(CT *c, CTV input) {
    CTV name = c->get(c->request, "service");
    return strcmp(c->text(name), "demo.echo") == 0 ? input : name;
}
```

## 单独验证引用定位

在 SDK 根目录旁建一个 `shift` 目录。以下两段分别保存为 `shift/plugin.json` 和 `shift/plugin.zig`。将[时间映射](Location.md)写成共享函数，取样与定位就会沿用同一个两秒偏移。

```json
{
  "abi": 49, "name": "demo.shift", "title": "偏移两秒",
  "formats": {"demo.clock": {"present": "value", "request": {"type":"object","fields":{"t":{"type":"number","default":0}}}}},
  "projection": "demo.clock",
  "schema": {"type": "object", "fields": {
    "source": {"type": "ref", "format": "demo.clock", "required": true, "locate": "custom"}
  }}
}
```

```zig
const ct = @import("cutrans");

fn sourceTime(t: f64) f64 {
    return t - 2;
}

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const q = c.clone(c.request()) orelse return null;
    if (!c.putNumber(q, "t", sourceTime(c.number(c.request(), "t")))) return null;
    return c.read(@intFromFloat(c.number(values, "source")), q);
}

export fn ct_locate(raw: *ct.CT, _: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const q = c.request();
    const list = c.array() orelse return null;
    if (c.get(q, "branch") != null) return list;
    const p = c.object() orelse return null;
    const t = c.number(c.get(q, "position"), "t");
    const to = c.object() orelse return null;
    if (!c.putNumber(to, "t", if (c.number(q, "reverse") != 0) t + 2 else sourceTime(t))) return null;
    c.put(p, "position", to);
    c.append(list, p);
    return list;
}
```

仍在 SDK 根目录运行下列两条命令。

```sh
python3 -B mock.py ../shift --locate /source --values '{"source":8}' --request '{"position":{"t":12}}'
python3 -B mock.py ../shift --locate /source --values '{"source":8}' --request '{"position":{"t":10},"reverse":true}'
```

第一条的 `result` 应为 `{"id":1,"revision":0,"source":8,"path":"/source","mode":"custom","positions":[{"position":{"t":10}}]}`。第二条返回上级时间 12。加上 `"branch":"loop"` 后应得到空数组，因为这段逻辑没有名为 loop 的分支。含多层数组时同样把路径给 `--locate`，例如 `/tracks/@picture/clips/@intro/source`。路径中的稳定键须对应 `--values` 中的 `$id`，传数组下标会被拒绝。

模拟器把 `--values` 的正数引用当作存在的来源。ref 接受多个投影格式时，用 `--format 8=demo.clock` 指定来源格式。逻辑中有 member 选择时，用 `--catalog` 提供公开目录。参数 `--id` 默认取第一个未被引用的正整数，`--revision` 默认 0，两者只标记模拟结果。真实来源是否存在、修订是否过期，以及来回切换时的历史和视图需要连接宿主核对。

只有 custom 调用 `ct_locate`，其他模式按声明直接求解。定位不执行 `ct_render`、不打开 `--read` 或 `--asset` 指定的媒体。请求只接受[定位约定](Location.md)中的字段，path 由模拟器填入。默认值和取值范围见[生成的定位字段表](Tools.md)。结果中的 `entry` 指明使用了 `ct_locate` 还是内建的 `locate`，`result` 可与 MCP 的 locate 响应直接比较。

定位的 member 同时带公开集合名和稳定键，例如 `{"collection":"tracks","key":"vocal"}`。正查请求与反查结果核对本包的 publish 和当前 values。另一侧从模拟目录取，例如 `--catalog '8={"tracks":[{"$id":"vocal","name":"主唱"}]}'`。省略需要的目录会提示补充。模拟器会拒绝裸字符串、无效键和不在指定集合中的成员。

模拟器一次验证一个目标。不模拟多作者事务合并或依赖失效。

## 状态恢复和外观

`--warmup JSON` 在正式取样前调用一次普通 `ct_render`，可以重复。每次都从正式请求出发，只覆盖对象中列出的顶层字段。传 `'{}'` 原样预热。比如声明了 `last` 的计数器可以先取 `--warmup '{"last":9}'`，再取 `--request '{"last":99}'`。不自动添加时间，也不继承上次预热的改动。每次都按投影声明校验请求，使用相同逻辑值，重建临时 state。成功且未标记 ephemeral 的[运算快照](Checkpoints.md)和可复用的实例可以留到下次调用。预热与最终请求在同一进程内，另起进程重新开始。只应提供整个测试中不变的上游与素材。

例如让插件在第 0 秒、第 5 秒和第 9 秒保存状态，再看跳回第 7 秒能否恢复第 5 秒的状态。将路径换成实际支持运算快照的插件，按需加 `--lib`、`--values` 和输入样本。

```sh
python3 -B mock.py "$plugin" --warmup '{"t":0}' --warmup '{"t":5}' --warmup '{"t":9}' --request '{"t":7}'
python3 -B mock.py "$plugin" --request '{"t":7}'
```

最终调用的 `staged` 记录快照提议，`restored` 记录实际命中的键、请求位置和恢复位置。两次的输出需完全一致。模拟器不重现运行端的压力淘汰，预算、依赖校验与跨请求并发需在宿主复验。

`--draw --appearance dark` 可测深色编辑图，默认浅色。只有 `ct_draw` 能观察到主题，`preview` 触发的 `ct_render` 仍得到 NULL。参考[外观约定](Appearance.md)。

## 按动作选择实现

将[选择实现示例](Capabilities.md)中的统计约定、平均值实现和调用者分别放在 `demo.api`、`demo.mean` 和 `demo.caller` 目录。调用者与提供者都直接依赖 `demo.api`。要实测选中的提供者，用 `--lib` 提供它的源码和依赖。在调用者的动作参数中填写 `provider` 和这个提供者自己的 `options`。

```sh
python3 -B mock.py demo.caller --action analyze --lib demo.api --lib demo.mean \
  --args '{"provider":"demo.mean","count":5,"options":{"weight":2}}'
```

空选择会得到 `MissingProvider`。未提供相应源码或包没有实现这个格式时，会得到 `UnavailableProvider`。改选后旧参数若不再适用，先检查 `args/options` 下的字段。模拟器按所选声明补充默认值。只有调用方本次动作可以用 `selected` 查找声明的入口。提供者拿到自己的上下文，因而能读取自己的附件和借用自己的实例。多版本同时安装、在途替换和卸载需在宿主验证。

运行 `python3 -B tests/test_functions.py` 可以直接复验两种实现和各自的实参，另测[类型化调用](Calls.md)的动态、联合、纯计算路径及错误签名。

## 按调用包验证依赖

```sh
python3 -B mock.py example/demo.query --lib example/demo.lookup --lib example/demo.table --warmup '{}'
```

[demo.query](../example/demo.query/plugin.zig) 只声明 `demo.lookup`。它用 `c.bind` 取得函数地址和调用上下文，`library.invoke` 会把 `library.call.raw` 自动传给这个函数。C 写法是 `CT *bound = NULL`，随后用 `c->symbol(c, "demo.lookup", "lookup", &bound)` 拿到函数地址，把 `bound` 作为函数的第一个参数。地址和上下文都只在本次同步调用内使用。见[公共库调用与替换](Calls.md)。

[demo.lookup](../example/demo.lookup/plugin.zig) 将 `demo.table` 同时列在自己的 `requires` 和 `link` 中。调用已链接的函数时，用 `c.linked("demo.table")` 取得该包的调用上下文。无需传入 CT 的纯函数仍可直接调用。[demo.table](../example/demo.table/plugin.zig) 借用自己的表，无需指定提供包。整条链共享本次请求、临时内存和借用的截止时间。每层读取自己的附件、查找自己的依赖。

这条命令会得到 `result.value = 169`。预热和正式请求各调用一次，`entries` 中只有 `demo.table` 提供的一个实例，`instances` 中创建和命中各一次。把 `--memory-budget 0` 加在命令末尾，结果仍为 169，实例创建数为零。若从 `demo.query` 直接越级借用 `demo.table`，即使传入了全部 `--lib` 也会得到 `UndeclaredDependency`。运行 `python3 -B tests/test_bindings.py` 可核对依赖替换前后的上层 CTI 字节与失败诊断。

## 运行实例和摘要

用 `python3 -B tests/test_instances.py` 编译[查表示例](Instances.md#接口)。脚本分别冷算和预热两次后再算，结果都是 169。预热一组的 `instances` 报告应为 `{"creates":1,"hits":2,"destroys":1}`，即首次建表，后两次复用，退出前释放一次。测试还会用 C 编辑器在借用独占实例期间调用 `preview`，核对内层和外层各自拿到独立对象。入口返回时收回该次未归还的借用，异步任务开始前借用已经失效。

同一次模拟中，每个包名只有一份实现和依赖。显式指定其他提供包时须在本包的 `requires` 中声明，并用 `--lib` 提供。模拟器串行调用，实例上限为 1024，实例保留预算默认为 128 MiB，可传 `--memory-budget` 覆盖。传 0 可以检查私有路径。返回的 memory 中，current 和 peak 分别记录当前用量与各自峰值。detachedBytes 表示持有者与分配者寿命不同，原分配者已归还而下游仍在使用的字节，已包含在总量里。真实设备、并发等待、后台回收和多版本切换须在[宿主](Runtime.md#运行时资源)核对。

顶层 `entries` 是最后一次同步调用完成后、实例销毁前的快照。`entries[].pool` 为该实例最近一次有效的 `reportPool`，没有报告时为 null。报告描述插件内部的使用和闲置情况，不再加到分配器统计里。模拟器记录 `idleDelayMs`，自动回收时机留给宿主验证。可用 `--warmup '{}'` 配合 `--shrink` 直接测试收缩和再次计算。

当实例分配被拒或构造失败时，`instances` 会增加对应的 `allocationDenied` 或 `failures` 计数。构造器返回空时，只有该实例自己的分配器在本次构造期间明确遇到预算不足才返回 `.budget`。另一个实例的拒绝不改变本次状态。构造器缩减需求后成功返回对象时，状态仍为 `.ok`。

`assetDigest` 读取 `--asset` 指定的素材内容摘要。`fileDigest` 先用 `file` 的相同规则检查附件，再按 [打包收据](Spec.md)的规则算出整个包的摘要。模拟时请将实际要打包的全部附件放在包源码旁的 `files/` 下。同一包里的两个路径返回相同摘要。只改另一个附件，也会改变这个包的摘要。

## 能验证的范围

运行 `python3 -B tests/test_author.py` 可单独验证三个 Zig 示例和本文的 Zig 服务、定位片段。运行 `python3 -B tests/test_delivery.py` 可独立验证 C 工作线程和 Zig 直接完成的两种交付方式。[完整示例](../tests/test_delivery.py)会核对头文件与模拟器的结构大小、输出字节、取消回调和句柄等待次数，并验证快照复用与冷算一致、主题不会传入投影，以及相邻两个 ABI 均被拒绝。传给 pending 的 job 可以为空，start 与 join 仍要提供。

同一脚本还用 Zig 调用[画布](Canvas.md)和[时间尺](Timeline.md)。每页 4 秒，跳到第 14 秒时，第 12 秒是本页起点，游标应在正中间。反查应回到第 14 秒。切换主题后，编辑图按语义颜色重绘。

对照[投影交付](Delivery.md)验证异步实现。模拟器在 ct_render 返回后实际调用 start，收到 finish 并执行 join 后才读取结果。完成的调用会带 `"pending":true`。加 `--cancel-pending` 可让票据从启动起报告取消，运行应以错误退出。所有分支都要调用一次 finish，否则模拟器会继续等待。调用 ephemeral 时结果带 `"ephemeral":true`。模拟器没有共享投影结果缓存，cacheAvailable 返回 0。deviceHandle 不触发 CPU 等待。真实资源同步、缓存压力和跨任务取消要在宿主复验。

校验逻辑的 ct_validate 不能使用 file 或 progress。宿主为绘制记录实际读取。

每次调用都在子进程执行本机代码，退出后清理模拟库。插件自身访问文件和网络的行为仍会生效。跨合成读取可用 `--read 编号=JSON` 提供固定投影，`--asset 编号=路径` 提供素材。独立编辑器也可以用 `--input` 为 `preview` 指定投影。运行 `python3 -B mock.py --help` 查看其他选项。

模拟器能核对回调、清单中声明的字段、结果和手势。编辑器返回的动作请求只记录在 `actions` 中。实际安装、运行时联合优化、提交、撤销、保存、窗口交互和其他平台的执行结果仍需要在对应宿主验收。

真实安装也会检查声明和布局，随后核对包内容、位码和本机平台。用 `Client(exe, home=独立目录, mode="isolated")` 后调用 `c.call("install", path=安装包绝对路径)` 可复核诊断。控件的实际排布、当前选中行、点击和绘制效果需要在桌面观察。
