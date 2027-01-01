# 运行实例与借用

安装包只提供候选。声明依赖规定一个包可以用谁的能力。首次查找函数时，运行时按依赖装入代码。需要昂贵的上下文时，插件再申请运行实例。三件事分别发生，安装声库不读取全部样本，加载编辑器也不会创建所有推理会话。

| 需要保留什么 | 存在哪里 |
| --- | --- |
| 影响结果的参数、选用的声库或素材 | 逻辑 Schema 和作品引用 |
| 某位作者的工具、取景和临时监听 | 编辑视图 |
| 仅当前求值器用的解码游标和临时数据 | 私有 state，可随时重建 |
| 多个调用能共用的只读索引、计算管线，或逐次独占的工作对象 | 本页的运行实例 |
| 交给下游的像素、采样、设备缓冲 | 投影及其 [resource](Delivery.md) 所有权 |

只需要局部变量或私有状态的插件无需申请实例。运行实例可以丢失，不能用于传递必须保存的作品状态。没有命中时，结果必须和命中时相同。读取作品参数和真实依赖仍用公开访问器，命中时同样读取。宿主不能从借用键推测作品依赖。

## 接口

在插件入口里获取，使用完即归还。下面这段函数可放在一个已有的 Zig 插件里。示例用一个无状态的查表运算演示所有权，实际应用应先测出创建成本再决定是否保留。

```zig
const ct = @import("cutrans");
const std = @import("std");
const Table = [256]u32;

fn build(_: ?*anyopaque, memory: *ct.Memory) callconv(.c) ?*anyopaque {
    const table = memory.allocator().create(Table) catch return null;
    for (table, 0..) |*entry, i| entry.* = @intCast(i * i);
    return table;
}
fn drop(ptr: ?*anyopaque, memory: *ct.Memory) callconv(.c) void {
    const table: *Table = @ptrCast(@alignCast(ptr.?));
    memory.allocator().destroy(table);
}
fn square(c: ct.Call, n: u8) u32 {
    const lease = c.acquire(.{
        .kind = "square-table/1", .key = "",
    }, null, build, drop) orelse return @as(u32, n) * n;
    defer lease.release();
    const table: *const Table = @ptrCast(@alignCast(lease.object));
    return table[n];
}
```

C 调用顺序见 [Cutrans.h](../api/Cutrans.h) 的 acquireInstance 和 releaseInstance。成功会返回本次借用的令牌，同时写入对象指针。即使两次拿到同一地址，令牌仍然独立。Zig 的 [Lease](../api/Cutrans.zig) 把两者放在一起。

- provider 默认是调用包。要让不同插件复用同一个库的对象，消费者在 requires 里声明提供包，使用它规定的 provider 包名、kind、key、模式和构造函数。运行时按提供包及其依赖的内容区分版本。不要把安装路径、临时指针、环境内的素材编号当作全局身份。
- kind 为 1 至 128 字节 UTF-8 名称，代表提供者保证的对象布局和操作约定。key 为 0 至 4096 字节，按内容比较。输入数据摘要、模型参数、设备或布局有差异时应改变键。多段变长数据要带长度。插件负责键和实际内容一致。
- mode 默认 shared。不可变或内部能安全并发的对象可以共享。exclusive 让一个对象同时只借给一个调用，其他调用可另建同键对象。每次取得后重置私有游标。需要延续某个时间序列的状态请单独维护。
- hint_bytes 默认为 0。只在已知整组需求时提供可选的预检提示，不计入占用，也不参与去重。零保留预算禁止创建可复用实例，普通临时计算仍可用。
- 创建函数只在需要时同步运行，arg 仅在此期间有效。失败时自行清理部分成果并返回 null。不得把 CT、CTV、请求缓冲或其他借用留在对象里。不要在创建或析构回调里递归申请实例或等待另一条求值链。先准备所需依赖，在外层按依赖顺序借用，逆序归还。保留的对象必须独立拥有它在归还后还需要的资源。
- 申请被拒绝、预算不足或构造失败均可能得到 null。先用 `c.cancelled()` 检查本次调用是否已取消，已取消就直接结束。仍有人需要结果时，可以直接计算、另建私有临时对象或返回可定位的错误。不要在实时音频回调中申请、等待或释放。
- release 仅可调用一次。最迟在本次入口返回前结束访问，宿主在调用清理时收回遗留借用。不得把借用转交给 pending、后台线程、投影或下一次调用。发布异步结果前，需把输出使用的数据转为独立所有权。销毁函数可能在其他线程运行，须能安全独立执行。

## 在命中前识别输入

`c.assetDigest(id)` 返回素材内容的 SHA-256，`c.fileDigest(package, path)` 返回指定附件所属整个包的 SHA-256。两者都是本次调用借用的 64 字符小写十六进制字符串，参数与依赖记录分别同 asset、file。没有对应输入时无法取得摘要。使用附件时还要把包内选择和路径放进键，两个附件可能属于同一个包。每次求值都获取当前摘要，然后再查实例，无需重读整个声库。即使重用对象，仍须保留本次实际用到的输入依赖。

## 准备、复用和回收

预热就是在已有需求但尚未到达使用时刻时，提前执行同样的申请和归还。无需另一套键或启动声明。可在后台作业或已有的预测求值中准备。不要为预测改变作品，不要遍历所有可安装资源。预热后的对象随时可能被回收，实际使用时仍按同一接口申请。

最后一次归还后对象可暂留。内存紧张时先回收闲置对象。运行时在销毁完成前保留创建者的代码。用 [runtime.resources 和 runtime.trim](Runtime.md) 分别观察和释放闲置对象。正在借用的实例不得被强制销毁。退出运行时后，重新进入须能冷启动。清理不能改动 CUT、视图或投影结果。

设备也有独立的运行寿命。播放流分别拥有播放位置、队列和监听快照。共用输出设备不会合并观察者的视图。跟随同一流时不重复向设备送样本。详见[试听](Monitoring.md)。


## 资源池和存储归属

在普通调用中，`c.allocator()` 产生标准 Zig 分配器。C 使用 `c->memory` 的 alloc(context, bytes, alignment) 和 free(context, pointer)，对齐按字节传入 1 至 1,048,576 之间的 2 的幂。分配失败返回空。临时数据只能活到返回，pending 工作线程最多用到 join。实例使用构造、析构收到的同一个 `*ct.Memory`，其分配器可留在该实例中。跨线程分配不靠线程号推断归属。销毁时先结束线程再释放存储。调用分配器不能留给实例，实例分配器不能留给独立输出。

提供池可以只发布计算库。以两个消费者需要同一批页为例，在公共库里用同一 provider、kind、key 和构造函数借用页池实例，消费者都在 requires 和 link 声明这份库。库可导出接收 `*ct.CT` 的借还函数，或把 `*ct.Memory` 传给任意层的库函数。给子算法提供切片、子分配器或池自己的句柄都可以。底层只为实际取得的整页记一次费用。并发共享的可写池必须自行同步，独占的工作区则选 exclusive。释放子块后整页若还在池内，继续计入保留量。池不必有合成、按钮或专门的安装入口。不要让宿主根据包名解释设备和数据。

若外部库绕过分配器，由最接近分配的适配层调用 `memory.account(bytes, .known)` 取得票据。只能估算时用 `.estimate`，无法测量用 `memory.account(0, .unknown)`。C 对应 external(context, bytes, kind)，以同一张表的 free 归还。失败不能假装已预留。外部对象释放后再释放票据。对已计量的上游分配、子块或同一份别名不得重复申请票据。构造失败自行清理外部对象。私有库、线程栈和驱动缓存可能不在账内。运行时统计反映分配请求和外部票据，不能直接换算成物理页。

## 交接与归还

只有下游确实要继续使用原始分配时才需要独立持有。普通的音画输出直接用 `c.buffer()`。要把自有分配交给一个可能晚于当前实例退出的读取器，在原持有人还没有归还时执行 `const storage = memory.hold(@ptrCast(bytes.ptr)) orelse return error.OutOfMemory;`，传入分配起点，不能传入切片中间地址。把 bytes 和 storage 一起交给读取器。原持有人调用 `memory.give(ptr)` 归还分配（C 调用 free 回调）。此时请勿用标准分配器 free 或 destroy，调试构建可能先用未定义值覆盖仍被借用的字节，后者在最后一次访问结束后调用 `storage.drop()`。C 对应 retain(context, token) 和返回的 release(context)。每次成功持有必须各归还一次。

多个读取器引用同一分配只计一份。原持有人归还后这份存储改列入 detached，最后一位读者归还才真正释放。独立持有只保证所分配字节的寿命，不能延长 CT、分配器、用户指针指向的其他对象或插件代码的寿命。对于外部票据只延续计量，实际外部对象的引用仍须由适配层持有。不要依赖一个可能在插件卸载后才执行的插件函数，交接时优先使用宿主提供的独立释放函数。未知量只能通过底层提供者或设备统计进一步确认。

## 内存压力与闲置收缩

宿主管理借用、预算和释放时机。插件自行决定哪些内部储存可以重建。普通池可省略收缩函数。公开的 C 回调 `acquireInstance` 在 destroy 与输出指针之间接收可空的 `CTShrinkInstance`。低层 Zig 用 Instance.shrink，ct.Pool 自动使用 T.shrink。一个包内同一 kind 的构造、收缩和析构必须一致。

```zig
// T 中 bytes 是可空的 []u8。缺失时由下一次使用者按需重建。
pub fn shrink(self: *@This(), memory: *ct.Memory) void {
    if (self.bytes) |b| memory.allocator().free(b);
    self.bytes = null;
}
```

- 调用 `runtime.trim` 时省略 level，销毁闲置实例并请求关闭空闲声音设备。传 warning 时保留闲置实例本身，请求收缩可重建内容，并允许释放低价值投影缓存、短暂抑制预测。传 critical 时可直接销毁闲置实例并回收可丢弃的投影缓存。任何路径都须保留活跃借用、仍在使用的输出和已提交的作品。
- 每次收缩只访问当时可用的闲置对象，每个至多一次。回调期间宿主独占该实例，不持有实例池锁或会话锁。不得重入借用，不等待用户输入，插件自己同步内部线程。不得依赖回调必然先于析构。构造失败、取消和重建都要验证。
- 真正释放后才归还分配或外部票据。第三方共享环境需由实际持有者配对关闭。若库自身支持共享，每位使用者可成对取得和释放一份引用。不得以模型会话已关推断整个底层库不再占用内存。分配量与进程的物理计费独立观察。
- 例子中的共享对象若有并发读取者，必须自行同步重建。普通不透明对象无需编造估值。收缩减少的账面字节只描述相应实例，移交到其他读者的存储仍需等最后一次归还。

### 观察压力

在 SDK 中执行 `python3 -B mock.py 包目录 --warmup '{}' --shrink` 可模拟一次原请求预热、收缩、再取样。需要指定投影字段时，传 `--request` 给正式请求，用 [--warmup](Mock.md) 逐次覆盖想改的字段，无时间格式也能测试。检查 shrunk、shrunkBytes、instances.hits 和最终输出。mock 只调用插件的闲置收缩函数，不模拟设备、操作系统通知和多个观察者。

`runtime.resources` 中的 pressure.level 是平台最近一次通知的状态。monitoring 表示实际监听能力，processBytes 是系统对整个进程的物理计费，不可用时为 null。它与受管内存有重叠，不能相加或相减来判断泄漏。lastLevel 记录最近一次压力回收（含手动请求）。普通清理不模拟系统压力。系统压力持续时抑制额外预测，严重压力下暂缓新增可丢弃的缓存，运行实例在最后一次归还时释放。系统压力恢复正常后恢复复用和预测资格。手动 critical 只做一次清理，不会让后续申请持续失败。

收缩时的 shrinking、shrinkingBytes 描述暂时独占的闲置资源。累计 shrinks 和 shrinkBytes 表示已完成回调次数和相应实例账面净减少正值的合计。allocationDenied 统计实例分配被拒，涵盖已建对象扩容失败。它与借用拒绝和构造失败分别计数。`runtime.trim` 的 shrunk、shrunkBytes、trimmed、evictedResults 分别描述本次收缩次数、减少的字节、销毁的闲置实例和摘除的缓存索引。allocatorReleasedBytes 是系统分配器清理空闲页的返回值，未调用或平台不支持时为 null，不能与收缩量相加。

## 提供自己的池

构造时没有额外参数，可以用 `ct.Pool(T, void)`，借用时第三个参数传 `{}`。对应的构造函数写成 `pub fn init(m: *ct.Memory, _: void) !T`。空结构体参数也可用，池与构造函数要引用同一个具名类型。插件内的大量小对象可以先借一整页再分配，保留的整页由宿主自动计量。


池是一份普通插件 API。用 `ct.Pool(T, Args)` 可以直接将带 init 和可选 deinit 的 Zig 类型包成可借用对象。构造时的 Args 只是本次输入，只有提供者、实际依赖、kind、key 和借用方式共同决定身份。影响布局的选项都要纳入 kind 或 key。改变内容时，不要继续使用旧键。

下面这个库向调用方提供独占的 64 KiB 工作区。消费者可以在其中摆放自己的算法对象。宿主只记录整块实际存储和控制对象。无需向宿主声明算法用多少个临时对象，也不需要为这个库声明合成。将第一段放在 demo.pages/plugin.zig，清单为 `{"name":"demo.pages","abi":46,"title":"工作页"}`。

```zig
const ct = @import("cutrans");
const Page = struct {
    bytes: []u8,
    pub fn init(m: *ct.Memory, size: usize) !Page {
        return .{ .bytes = try m.allocator().alloc(u8, size) };
    }
    pub fn deinit(page: *Page, m: *ct.Memory) void {
        m.allocator().free(page.bytes);
    }
};

export fn page_borrow(raw: *ct.CT, size: usize, ticket: *?*anyopaque) ?[*]u8 {
    const c = ct.Call{ .raw = raw };
    const page = ct.Pool(Page, usize).borrow(c, .{
        .provider = "demo.pages", .kind = "page/1", .key = @import("std").mem.asBytes(&size),
        .mode = .exclusive,
    }, size) orelse return null;
    ticket.* = page.lease.token;
    return page.item.bytes.ptr;
}
```

消费者声明 `"requires":["demo.pages"],"link":["demo.pages"]`，打包或模拟时加 `--lib demo.pages`。导入的函数签名由提供者规定。消费者可以按下面的方式保留独立算法的分配器接口。临时路径同样自动计量。预热由普通借还完成。

```zig
const std = @import("std");
const ct = @import("cutrans");
extern fn page_borrow(raw: *ct.CT, size: usize, ticket: *?*anyopaque) ?[*]u8;

fn calculate(a: std.mem.Allocator) !u32 {
    const samples = try a.alloc(u32, 128);
    defer a.free(samples);
    for (samples, 0..) |*slot, i| slot.* = @intCast(i * i);
    return samples[12];
}

export fn ct_render(raw: *ct.CT, _: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    var ticket: ?*anyopaque = null;
    var pool: std.heap.FixedBufferAllocator = undefined;
    const page = page_borrow(raw, 65536, &ticket);
    defer if (ticket) |token| raw.releaseInstance.?(raw, token);
    if (c.cancelled()) return null;
    const a = if (page) |ptr| blk: {
        pool = .init(ptr[0..65536]);
        break :blk pool.allocator();
    } else c.allocator();
    const n = calculate(a) catch return c.fail("空间不足");
    const out = c.object() orelse return null;
    return if (c.putNumber(out, "value", @floatFromInt(n))) out else null;
}
```

运行 `python3 -B tests/test_pool.py` 用独立目录中的两包验证此例。需要更复杂的池时，可以在提供者内维护自己的页表、可用槽位、对齐和归还策略。共享池应在库内部处理并发，客户端只按约定取得对象并归还。设备私有的地址不一定能被 CPU 直接读取，应使用提供者规定的句柄。整个可重建池可以在最后一位使用者归还后被宿主释放，不能把作品所必需的唯一一份数据放在其中。
