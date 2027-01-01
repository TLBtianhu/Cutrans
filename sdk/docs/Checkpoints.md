# 0.49 可恢复的运算状态

只在 `ct_render` 中使用两个可选接口。一次跳转要从零处理 32 秒音频时，如果曾在第 30 秒保存过滤波状态，并且处理历史的输入仍有效，就只需补算 2 秒。快照留在内存，可随时淘汰。它不改变 CUT、合成的唯一投影、编辑器或观察者。

```c
CTV (*restore)(CT *, const char *key, uint64_t at, uint64_t *found);
int (*checkpoint)(CT *, const char *key, uint64_t at, CTV bytes);
```

- 同一空间内，以合成、插件和 `key` 区分独立序列。键为非空 UTF-8 字符串，最多 128 字节。插件把状态布局版本及所有改变历史计算的请求条件放进键，如采样率、声道布局、模拟步长、成员标识。只把序列位置单列为 `at`，单位由作者规定。不能把视图编号或进程地址当作序列身份。
- `restore` 返回已发布且仍可复用的最近一份状态，`*found <= at`。传入可写的 found 指针，未命中时返回 NULL。用 `data` 读取，字节只读且仅在本次调用有效。不要强转指针对齐，拷贝至自己的变量。命中仍需验证状态结构。未命中、运行端未保留或对象已失效时从初始状态算起。
- `checkpoint` 接受 `buffer` 构造的非空字节，最多 1 MiB。返回 1 表示已暂存，0 表示跳过。实际保留还取决于整个求值是否成功、是否可复用、依赖和预算。不能依赖本次调用立即读回。不要写入指针、CTV、句柄或未初始化的填充字节。仅在状态完整后提交，后台线程不能调用这两个函数。
- 通过 SDK 正常读取逻辑、上游和素材。宿主复核保存时记录的实际输入，恢复后继续追踪这些依赖。草稿、未成功的求值及标记为 `ephemeral` 的结果不发布新状态。需要不可追踪外部输入时请勿使用快照。统计投影调用次数不能证明算法从头执行。请另用独立程序对照完整结果。

下例约定位置 n 表示已经完成 [0,n) 的所有步。业务函数 step 只更新 state。先恢复到不晚于目标的状态，再从下一步继续。状态简单时可直接使用无符号整数，复杂结构由作者定义稳定布局。

```c
static uint64_t advance(CT *c, uint64_t first, uint64_t seed) {
    uint64_t state = seed, next = 0, found = 0;
    const char *key = "simulation/v1/fixed-step";
    CTV saved = c->restore(c, key, first, &found);
    if (saved) {
        size_t size = 0;
        const void *p = c->data(saved, &size);
        if (p && size == sizeof state && found <= first) {
            memcpy(&state, p, sizeof state);
            next = found;
        }
    }
    while (next < first) {
        state = step(state, next);
        ++next;
    }
    if (next && (!saved || found != next)) {
        void *p = NULL;
        CTV bytes = c->buffer(c, sizeof state, &p);
        if (bytes) {
            memcpy(p, &state, sizeof state);
            (void)c->checkpoint(c, key, next, bytes);
        }
    }
    return state;
}
```

实际项目按重算成本选择快照间隔。至少验证一次顺播、后跳、回退、修改真实来源、修改无关内容和清空缓存后重算。相同输入与时间的样本必须和独立冷算一致。

## 核对一次恢复

用 `observe` 的顶层参数 `stats=True` 观察。它跳过跨请求的投影结果缓存，仍允许恢复运算状态。返回的 `stats.checkpoints` 按实际检查顺序列出这次求值及嵌套求值的事件。最多保留前 128 条，超出时 `stats.checkpointsTruncated` 为 true。这与投影调用列表 `stats.samples` 的上限分开计算。关闭统计时不收集这些事件。

例如，插件请求恢复到第 30 步。第 25 步保存时读取的输入已经改变，宿主再尝试第 10 步并成功恢复。补算到 30 后，插件提交了新状态。

```json
[
  {"id":3,"key":"run","op":"restore","at":"30","position":"25","bytes":16,"status":"invalid","reason":"dependencyMismatch"},
  {"id":3,"key":"run","op":"restore","at":"30","position":"10","bytes":16,"status":"hit","reason":null},
  {"id":3,"key":"run","op":"checkpoint","at":"30","position":"30","bytes":16,"status":"staged","reason":null}
]
```

- `id` 是实际调用接口的合成编号，`key` 为插件给出的序列键。`at` 是请求位置，`position` 是被检查或提交的状态位置。两者使用十进制字符串，以完整表达无符号 64 位整数。位置单位由插件定义。`bytes` 只计这份状态的数据长度，不含读取记录和内存管理开销。
- `restore` 按位置从近到远检查候选。每个失效候选记录一条 `invalid`，`dependencyMismatch` 表示保存时的输入或依赖包无法通过复核。找到可用状态时以 `hit` 结束。没有候选时返回 `miss` 和 `notFound`，全部失效时返回 `miss` 和 `allInvalid`。未找到状态时 `position` 为 null，`bytes` 为 0。没有候选也可能是状态已被回收。
- `checkpoint` 返回 1 时记录 `staged`。暂存后仍可能因求值失败、取消、出现不可复用输入或回收而无法再次使用。要确认实际复用，请检查后续观察中的 `hit`。
- 宿主跳过恢复或暂存时记录 `skipped`。原因包括 `disabled`、`draft`、`ephemeral`、`cancelled`、`background`、`untracked`、`batchFull`（单次求值已暂存 32 份）、`tooManyInputs`、`memory`（预算或分配失败）及 `unavailable`。在接口入口就被拒绝的非法参数不会进入统计。诊断不返回状态内容。
