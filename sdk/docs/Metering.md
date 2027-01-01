# 怎样核对分配、共享和原生池

用 `runtime.resources` 查询同一进程内的读数。先确定一块存储由谁申请，再看此刻谁还在使用。一个实例有两位借用者，只在 `entries` 中出现一次。两个观察者拿到同一块输出也只分配一次。查询只读已经记录的数字，不为统计唤醒插件或等待设备同步。

## 读摘要、明细或一页

持续观察使用 `c.call("runtime.resources")`。宿主直接读取计量器，返回[全进程摘要](Runtime.md#运行时资源)，省去 `entries` 和 `entryPage`。要核对全部实例与总数，用同一次 `c.call("runtime.resources", instances="all")`。每行有进程内递增的正整数 `instance`，同一实例反复借用、收缩或进入销毁时仍用原号。即使同名、同版本、同一种类的独占对象也各有号码。重新创建会分新号。进程退出后号码失效，不能用来引用作品、借用对象或还原插件的私有键。

只看一个提供包时，传完整包名。下例每次最多读 8 行，最后再用号码查一个实例。

```python
query = {"provider": "ct.mlx", "limit": 8}
seen = []
while True:
    report = c.call("runtime.resources", instances=query)
    for row in report["entries"]:
        seen.append(row["instance"])
        print(row["instance"], row["kind"], row["bytes"], row["pool"])
    after = report["entryPage"]["nextAfter"]
    if after is None:
        break
    query["after"] = after
if seen:
    current = c.call("runtime.resources", instances={"instance": seen[0]})
    print(current["entries"])  # 可能已销毁，此时返回空数组
```

`instances={}` 从第一行开始，按实例号递增，默认读 64 行。`limit` 取 1 到 256。`provider` 与 `instance` 都是精确匹配，同时传入须同时满足。明细请求都返回 `entries` 和 `entryPage`。其中 `total` 是本次采样中符合筛选的全部行数，`offset` 是其中号码不大于 `after` 的行数，`nextAfter` 是还有后续行时本页最后一行的号码，已读完为 `null`。筛选和分页均不改变顶层统计范围。

每次读取都取当前状态。翻页时保持筛选条件相同，已读行被移除不会导致跳过后面的行。期间销毁的实例可能消失，新建的也可能出现。需要用行求和核对一次读数时请取完整报告。`runtime.trim` 默认返回动作结果和全局摘要，也接受 `instances="all"` 附带回收后的全部行。它拒绝筛选对象，回收始终覆盖整个进程。

## 宿主计量

| 申请或交接动作 | 当前读数 |
| --- | --- |
| 用构造时收到的 `*ct.Memory` 分配 | 相应 `entries[]` 行和顶层 `bytes`。行是总数的明细 |
| 用 `c.allocator()` 分配调用临时区 | `scratch.bytes`。异步工作可以持续到 join |
| 原持有者归还，先前 `memory.hold` 的读者还在 | 从原列转到 `detached.bytes`，最后一份持有释放后归零 |
| 通过 `c.buffer()` 分配输出 | `cache.outputBytes`。输出同时被投影缓存持有的部分列在 `cache.sharedBytes` |
| 投影缓存中的结果和仍在使用的在途结果 | `cache.currentBytes = cache.tableBytes + cache.inFlightBytes` |

合并缓存和输出时直接读 `cache.uniqueBytes`，即 `currentBytes + outputBytes - sharedBytes`。例如一份 4 MiB 输出完整保留在 5 MiB 缓存中，这两项合计 5 MiB。缓存表移除数据后仍可能有在途读取。各缓存计数器独立采样，并发中可能相差一个分配或释放的时刻，精确比较请等相关任务结束。

实例、临时区和独立持有的存储都按来源列出 `managedBytes`、`knownBytes` 和 `estimatedBytes`。各自的 `bytes` 为这三项之和。外部对象完全无法计量时用 `memory.account(0, .unknown)`，`unknownCount` 按对象计数。只知道一张票据仍在，无法据此推断字节数。估计和未知的来源要保留在报告中。

## 原生库的内部读数

模型可能已为权重登记外部票据，底层设备库还能看到同一批权重和额外的空闲页。由实际拥有池的库报告这份读数。不要为同一批权重再开票，也不要让每个调用者都报告一遍共享池。

```zig
// m 来自该实例的构造或收缩回调。三个容量的单位均为字节。
fn sample(m: *ct.Memory, active: u64, idle: u64, reclaimable: u64) void {
    m.reportPool(m, active, idle, reclaimable, 5000);
}
```

C 写作 `m->reportPool(m, active, idle, reclaimable, idleDelayMs)`。前三个数为 `uint64_t`，最后一个为 `uint32_t`。构造时、使用后归还前、收缩后都可以报告。多线程使用时由库确保三个数字来自同一批测量，按实际先后提交。实例结束前停止所有相关工作，不能保留已失效的指针。

在 `entries[]` 中按提供包、摘要和种类找到实例。未报告时 `pool` 为 `null`，实际测得零时保留零。每次报告整体替换，`reports` 记录有效报告次数。

```json
{"pool":{"activeBytes":8192,"idleBytes":4096,"reclaimableBytes":3072,"idleDelayMs":5000,"reports":2}}
```

这里的 3072 字节已经包含在 4096 字节里。临时分配器上的报告、可回收量超过空闲量的报告都忽略。每项容量须能用有符号 64 位整数表示。一个实例已闲置时，库里仍可能有其他模型的活跃分配。顶层 `idleBytes` 描述闲置实例的账面占用，行内 `pool.idleBytes` 描述库最后看到的空闲缓冲。报告不占预算，也不加入宿主的字节总数。驱动、线程和系统分配器保留的物理内存另行测量。

## 闲置后收缩

当实例提供了 [shrink](Instances.md#内存压力与闲置收缩)，并且最新报告的 `reclaimableBytes` 和 `idleDelayMs` 都大于零时，宿主从最后一次归还开始等待指定毫秒数。再次借用会中断这次等待，等最后一位使用者归还后重新计时。每段闲置至多自动尝试一次。没有可收缩的内容或只想报告时，将时长设为 0。压力通知仍可要求收缩，淘汰时也可能直接析构。

收缩后再报告实际测得的数值。原生池的空闲量可能下降，而实例的 `shrinkBytes` 仍为零，因为后者只统计归还到宿主账上的字节。先用两个调用者同时持有实例，确认一个人归还时不会收缩。全部归还后，等候回调并检查最新报告，再借用一次，核对结果和创建次数。分别试一次 [warning、critical 和普通清理](Runtime.md)，确认最后一位读者的结果始终有效。
