# 后台动作

耗时的动作可以把 `background` 写为 `true`。宿主在工作线程调用同一个 `ct_action`，将返回值和新素材暂存在发起任务的编辑空间里。作者采纳后，宿主才写入环境。可以用这个机制制作试听、渲染缓存或批量计算结果。

## 插件写法

下面的包可独立编译。合成有一项整数 `total`，动作用约定的步数计算累加值。示例中的循环很短，实际制作时将循环体换成自己的分块计算。

`plugin.json`

```json
{
  "abi": 49, "name":"example.sum", "title":"累加器",
  "formats":{"example.amount":{"present":"value"}},
  "projection":"example.amount",
  "schema":{"type":"object","fields":{"total":{"type":"integer"}}},
  "actions":{
    "calculate":{
      "title":"分段累加", "background":true,
      "args":{"type":"object","fields":{
        "steps":{"type":"integer","default":100,"min":1,"max":10000}
      }}
    }
  }
}
```

`plugin.c`

```c
#include "Cutrans.h"

CTV ct_render(CT *c, CTV values) {
    (void)c;
    return values;
}

CTV ct_action(CT *c, const char *name, CTV values, CTV args) {
    (void)name;
    int count = (int)c->number(c->get(args,"steps"));
    int total = 0;
    for (int i=0; i<count; ++i) {
        if (!c->progress(c, (double)i/count, "正在累加"))
            return c->fail(c, "已取消");
        total += i+1;
    }
    CTV next = c->clone(c, values);
    c->put(c, next, "total", c->num(c,total));
    return next;
}
```

后台动作有自己的求值器，读取任务开始时固定的合成、素材和插件。使用 `c->read`、`c->asset` 取当前任务的输入。视图或其他合成可能同时调用同一插件，避免修改进程全局变量。切勿在后台操作窗口或保存宿主传入的指针。

同步入口可以用 `c.cancelled()`（C 调用 `c->cancelled(c)`）检查是否取消，这不会写入进度。提交 pending 后，工作线程只能使用完成票据的 cancelled。

`progress` 的第一个业务参数是 0 到 1 的完成比例，第二个是 UTF-8 文本。返回 0 时尽快释放自己创建的资源并返回。宿主不会中断正在执行的机器指令，耗时调用之间要主动检查取消状态。即使插件忽略了取消，宿主也会丢弃迟到的结果。

需要生成素材时用 `c->buffer` 填好字节，再调用 `c->store` 并把返回的临时编号写进新逻辑的 `asset` 字段。暂存编号只有采纳后才生效。取消、丢弃和失败均不消耗环境编号。

只想[导出文件](Output.md)时，动作还要声明 `output:true`，调用者在 `job.start` 顶层给出 `output` 新目录绝对路径。成功后状态为 `exported`，无需也不能采纳。下文的预览、过期和采纳流程适用于未指定 `output` 的任务。

## 在桌面查看结果

在合成的检查器中运行动作，再打开「后台任务」。最新发起的任务排在上面。计算过程中可以查看进度或点「取消」。出现「待采纳」后，点「预览」检查结果。点「返回」保留提案继续编辑，点「采纳」将结果写入作品。「丢弃」会移除这条记录。已采纳的编辑可以通过撤销恢复。

预览可以显示数值、画面和声音波形。用「−1 秒」或「+1 秒」移动取样时间。macOS 上可以试听单声道或双声道投影。离开预览会停止试听。

## 从 MCP 发起并采纳

假设 SDK 的 `Client` 已连接，`space` 是当前打开的空间，已安装上例中的包。下面的动作把 1 到 100 加起来。完成后，`job.observe` 读到 5050，普通 `observe` 仍读到原值。只有 `job.commit` 成功后，普通观察才会读到 5050。

```python
import time

target = c.call("create", space=space, plugin="example.sum")["id"]
base = c.call("read", space=space, id=target)["revision"]
started = c.call("job.start", space=space, id=target,
                 name="calculate", args={"steps": 100}, revision=base)
proposal = {"space": space, "job": started["job"]}
while True:
    status = c.call("job.status", **proposal)
    print(status["status"], status["progress"], status["message"])
    if status["status"] not in ("queued", "running"):
        break
    time.sleep(0.1)

if status["status"] == "ready":
    if status["stale"]:
        print(status["staleReason"])
    else:
        preview = c.call("job.observe", **proposal)
        if preview["value"]["total"] == 5050:
            saved = c.call("job.commit", **proposal)
            print(saved["revision"], saved["createdAssets"])
elif status["status"] == "failed":
    print(status["error"])
```

| MCP 命令 | 必填字段 | 可选字段 | 结果 |
|---|---|---|---|
| `job.start` | space、id、name、args | revision、plugin、request、output | 参数和动作声明通过检查后入队，返回字符串任务号 job |
| [`runtime.prepare`](Preparation.md) | space、id | revision、player、request | 提前准备计算入口。显式传 request 时还会取样，返回独立任务号 |
| `job.list` | space | | 按发起顺序返回当前空间的 jobs |
| `job.status` | space、job | | 返回当前状态和进度，无需等待执行完成 |
| `job.observe` | space、job | request、player | 在当前环境的临时副本上观察合并结果，返回 preview=true |
| `job.commit` | space、job | | 采纳一次，返回 revision 和按暂存顺序分配的 createdAssets |
| `job.cancel` | space、job | | 取消排队、正在运行或待采纳的任务，保留记录。已采纳的内容不变 |
| `job.discard` | space、job | | 停止任务并移除记录，再次按该编号查询会失败 |

`job.start` 只接受声明了 `background: true` 的动作。同步 `action` 和编辑器返回的动作只接受普通动作。即使没有参数也要传入 `args={}`。开始时传 `revision` 会读取该修订，超出可读取的历史范围会返回 `StaleRevision`。任务入队后持有独立快照，即使后续历史轮换也能完成。开始和观察可以指定不同的取样请求。前者决定动作如何计算，后者决定如何观察待采纳结果。

同一编辑空间可以同时运行两个不同目标的后台动作。`job.start` 对同一目标合成的动作按发起顺序计算。采纳时才在环境中分配实际素材编号，任务完成的顺序不影响分配。动作从 `queued` 变为 `running`，成功后有待采纳结果的为 `ready`，直接交付文件的为 `exported`。其余状态有 `failed`、`cancelled`、`committed`、`discarded`。

同一份列表中还可能有 `kind` 为 `prepare` 的准备记录。准备的排队优先级低于后台动作，最多占用一个工作线程，可以和同一合成的动作并行。每次提交都有独立的任务号。相同准备可以共用一次计算，成功后状态为 `prepared`，没有待采纳结果。准备的计时、合并和取消见[代码准备和按需预热](Preparation.md)。

状态对象含 `job`、`id`、`name`、`status`、`progress`、`message`、`stagedCount`、`baseRevision`、`revision`、`stale`，失败时另有 `error`。`stagedCount` 只统计已就绪、尚未采纳的素材。任务和未采纳结果保存在内存中。关闭空间会取消任务并清空记录。

## 过期和重试

`baseRevision` 是计算的起点，`revision` 是查询时的环境修订。两者不同仍可能采纳。宿主先核对计算实际使用的输入，再把动作修改的字段与当前逻辑合并，最后校验整份提案。若输入改变或出现写入冲突，`stale` 为 true，具体原因见 `staleReason`。此时观察和采纳均会失败。可以撤销冲突改动后复查，也可以从新修订重新计算。预览后有人又编辑过作品，采纳时仍会重新检查。

动作按实际读取复核。通过 byKey 精确定位对象，按位置调用 at 则记录位置。任务采纳时也会核对它的上游投影、素材和查询结果。

动作返回的新对象行如果省略 `$id`，宿主会在计算完成时分配一次。多次预览和采纳共用这个对象键。

预览时的素材编号可能已被其他操作占用。采纳会按当时空闲编号重新分配，并只改写 schema 标为 `asset` 的对应字段。正式编号以 `createdAssets` 为准。一次撤销可以同时撤回动作修改和新增素材。
