# 0.49 · 引用定位

定位由引用者回答。每次只走一条已声明的 ref，宿主从该字段的值取得目标合成编号。路径用对象稳定键，例如 `/tracks/@picture/clips/@intro/source`。两条路径即使都引用 8 号合成，进入历史也各自独立。定位、试查、返回均不写入作品，不增加投影，不触发一次音视频渲染。

## 给插件作者

每个 `ref` 可声明一种定位关系，和该插件是否处理时间无关。省略 `locate` 时只知道引用路径，导航可打开目标，进入后位置为空对象。`"locate":"identity"` 原样传递整个 `position`，适用于两边采用同一位置定义的情形。它只有一个无名分支。仅在该集合明确沿用这条引用的目录时，正查和反查才原样传递 `member`。两侧都有同名成员不足以建立这种关系。

`"locate":"origin"` 明确声明目标不需要位置。嵌入画布可以直接打开，位置为空对象，独立定位没有候选，导航返回 mapped=false，允许原位返回。省略声明的引用也能手动打开，但嵌入画布会先提示进入来源，避免误以为两侧位置一致。

有变换、重复出现、方向或成员关系时用 `"locate":"custom"`，包中提供 `ct_locate`。例如沿河道桩号定位，父级用公里、子级用米，正查和反查分别调用以下两个方向。渲染也用 `metres` 换算，避免两处舍入不同。

```json
{"type":"ref","format":"survey.section","locate":"custom"}
```

```zig
const ct = @import("cutrans");

fn metres(km: f64) f64 { return km * 1000; }

export fn ct_locate(raw: *ct.CT, _: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const q = c.request();
    const from = c.get(q, "position");
    const list = c.array() orelse return null;
    if (c.get(q, "branch") != null) return list;
    const to = c.object() orelse return null;
    if (c.number(q, "reverse") != 0) {
        if (c.get(from, "metres") == null) return list;
        if (!c.putNumber(to, "km", c.number(from, "metres") / 1000)) return null;
    } else {
        if (c.get(from, "km") == null) return list;
        if (!c.putNumber(to, "metres", metres(c.number(from, "km")))) return null;
    }
    c.append(list, c.locationHit(to));
    return list;
}
```

宿主将引用路径放在 `request.path`，并补全 `request.reverse` 和 `request.position`。位置必须为 JSON 对象。位置字段、单位、缺省值及业务范围由插件定义和校验，宿主不补时间、采样率或坐标。只传目标能解释的位置，不能传整份编辑视图。参见[定位请求表](Tools.md#locate-的-request)和[模拟验证](Mock.md#单独验证引用定位)。

定位只依赖本合成只读的 values 和 request。state 与 editor 为空，不能改输入、保存指针或依赖上一次调用。宿主自动记录本次读取的逻辑。read、asset、store、preview、format、catalog、catalogQuery、selectKeys、file、progress、resource 和 handle 在定位期间不可用。可通过 link 或 symbol 复用只做定位计算的函数。[绑定上下文](Calls.md)沿用定位期间的限制。音频预读历史用于准备样本，不算进游标偏移。

### 媒体定位可用的辅助函数

只有双方采用相同的媒体位置约定时才使用这些函数。可直接查看 [Zig 实现](../api/media/Location.zig)和 [C 实现](../api/media/Location.h)。

| Zig | C | 行为 |
| --- | --- | --- |
| `ct.MediaLocation.input(c)` | `ct_media_position(c)` | 校验秒、采样率、信号和可选的完整画幅坐标。反查缺少采样率或信号时取进入时的 anchor。 |
| `ct.MediaLocation.at(c,t)` | `ct_media_time(c,t)` | 生成含秒数与已有采样约定的候选项。 |
| `ct.MediaLocation.point(c,hit,x,y)` | `ct_media_point(c,hit,x,y)` | 把同画幅内的位置填入候选，并保留原画幅。换画幅时插件自行换算和写入。 |
| `ct.MediaLocation.interval(c,first,until)` | `ct_media_interval(c,first,until)` | 为左闭右开定格区间生成候选。仍能定位到原锚点就保留，否则给出起点并要求确认。 |

## 如何回答多解和无解

返回候选数组，空数组表示当前分支无解。每一项必须有 `position` 对象，其他允许的字段见[结果字段表](Tools.md#positions-中的每一项)。候选不能改指别的合成。

* `branch` 区分循环、折返等分支。请求给了稳定分支名时，每项都须原样返回该键。找不到分支就返回空数组，不能悄悄选中另一个分支。
* `label` 为可读标题，可以重名或改名，不能用来反查。
* `confirm:true` 表示即使只有一个候选，也需调用者显式选中。例如父层第 10 至 15 秒定格在来源第 2 秒，反查时映射插件可以读取 `request.anchor`，判断原来的位置是否仍在定格段内。能保留就返回原位置。无法唯一确定时可返回 `{"position":{"t":10,"until":15},"confirm":true,"label":"定格段起点"}`，由调用者选择。宿主只看 confirm，区间含义由插件解释。
* `member` 表示目标公开投影的集合和键。正查请求属于引用者，结果属于来源，反查时对调。没有关系时省略。进入时可据此聚焦，不会把来源的编辑状态复制给引用者。

### 成员与依赖

例如引用路径 `/tracks/@lead/source` 已选定某条混音轨，定位到来源的 vocal 成员可返回 `{"position":{"t":2},"member":{"collection":"tracks","key":"vocal"},"branch":"pass2","label":"第二次经过"}`。反查时 member 会放回请求，若混音输出没有集合，反查结果应省略 member。不能把混音合成私有的 lead 冒充公开成员。

成员只允许 `collection` 和 `key` 两个字段。collection 用英文字母开头，其后允许英文字母、数字或下划线。key 使用 1 至 64 个英文字母、数字、短横线或下划线。格式错误报 `InvalidLocationMember`。宿主用该侧公开集合核对键，缺失报 `MissingLocationMember`，不在其他集合里尝试匹配。C 入口可用 `ct_location_key` 和 `ct_location_member`，Zig 入口用 `Call.locationKey` 和 `Call.locationMember`。在模拟器里加 `--catalog '8={"tracks":[{"$id":"vocal","name":"主唱"}]}'` 就能验证，无需音频。

宿主记录引用路径、两端合成、用到的公开成员和实际读取的逻辑字段。按稳定键读取某轨的速度，移动该轨不影响计算，改动速度则会使定位过期。按位置读取第一轨时换轨也会使定位过期。

### 逐层进入沿用的目录

假设 9 号合成引用 7 号，7 号和 5 号都声明 `"publish":{"tracks":{"source":"/input"}}`，两条 `/input` 依次指向 5 号和 2 号。只有 2 号声明 `"publish":{"tracks":{"path":"/parts"}}`。9 号的定位结果命中 `{"collection":"tracks","key":"vocal"}`，宿主沿这条链核对成员存在。第一次进入停在 7 号，返回公开的 `member`。7 号没有发布本地行，因而不返回 `selectionPath`。

继续按 `/input` 进入时，如果没有指定别的成员，`nav.enter` 会把上次命中的成员放入这次请求。若两层都声明 `"locate":"identity"`，第二次进入停在 5 号，第三次进入才到 2 号并得到 `selectionPath="/parts/@vocal"`。此时通用表单和声明了对应 `focus` 的编辑器可以选中这一行。另一条引用即使指向同一合成，也不自动带入这个成员。独立调用 `locate` 时需显式传入 `request.member`。使用 `custom` 的引用者仍自行回答位置和成员，`openOnly` 不执行映射。

宿主同时核对成员经过的各层引用。若 5 号改指另一份也有 `vocal` 的目录，旧历史的相关步骤会显示 `linked=false`。沿旧命中继续追踪或同步返回会报 `StaleReference`。普通返回仍能回到父层。确认新来源后，从父层重新进入。

## 给调用者

```python
slot = dict(space=s, observer="assistant", viewId="detail")
p = "/source"
q = {"position":{"km":1.25}}
hit = c.call("locate", space=s, id=parent, path=p, request=q)
if len(hit["positions"]) == 1 and not hit["positions"][0].get("confirm"):
    child = c.call("nav.enter", **slot, id=parent, path=p,
                   revision=hit["revision"], request=q)
    assert child["position"] == {"metres":1250}
    previous = c.call("nav.back", **slot, request={"sync":True,"position":{"metres":2000}})
    assert previous["id"] == parent and previous["position"] == {"km":2}
```

* `locate` 只查不跳，独立试查省略 position 时传空对象。返回 id、source、path、mode、positions 和 revision，mode 可为 identity、origin、custom 或 unknown。
* `nav.enter` 一次进入一层。成功返回目标 id、position、depth、path、revision、linked、mapped 和命中项的附加字段。继续进入时 id 用上次的目标。省略 position 沿用当前层的位置。未声明映射或 `request.openOnly=true` 时只打开目标，mapped 为 false，位置为空对象。
* 当命中含 member，按目标合成 publish 指定的集合查找。例如 layers 映射到 /parts，键 eye 对应 `selectionPath="/parts/@eye"`，path 仍然指上级的引用。若目标编辑器声明了 focus 且路径对应，进入时选中该行。
* `nav.back` 默认原位返回上级。仅 `request={"sync":true}` 反查并更新上级位置，反查保留进入时的路径、锚点、分支和来源成员。显式传 `request.position` 可指定反查起点。来源已删除或换源时同步返回报 StaleReference，普通返回仍可回原位，linked 为 false。上级已删除时报 MissingComposition。
* 多个候选或要求确认时返回 `ambiguous=true` 和 positions，位置和历史不变。选定后带上应答的 revision 重试原操作，把从 0 开始的下标写入 request.choice。无解和对未定位来源做反查都报 NoLocation。
* `nav.state` 返回 depth、revision 和从外到内的 history。每步保留 `request`、`hit`，以及按当前内容核对的 linked。历史非空时还给出当前导航的 id 和 position。用 `nav.clear` 清空当前历史。历史按 space、observer、viewId 区分，临时视图另按连接隔离。挂接[具名视图](Views.md)可继续其导航。成功进入、返回和清空将取消本视图未提交的手势，保留各合成的编辑器设置。重新 observe 获取本次编辑图。

### 在定位期间还有人在改作品

`revision` 说明本次定位从哪一版输入算出。它和应答到达时的最新修订可以不同。比如在修订 2 开始定位，另外两人只改了显色和文字，定位不依赖这两项时，跳转可以成功，应答仍为 2，当前环境可能已经到 4。编辑目标前用 `read` 取得该目标当时的值和修订。

- 请求一开始就带着已经过期的显式修订，可能收到 `StaleRevision`。若在选择多解候选，重新取候选再按分支和位置确认，别把旧下标直接套给新的候选列表。
- 计算期间若加速系数等定位依赖改变，可能收到 `StaleInput`。这次失败的跳转不会追加历史。用 `nav.state` 确认当前位置，按新输入重新定位。来源删除、路径消失或切换视图也可能使请求失去目标。

## 连续读取稳定路径

`ct_path_row` 从本合成的对象中取一行。以 `/tracks/@picture/clips/@intro/source` 为例，分别在轨道数组和片段数组中按 `$id` 匹配。两条轨道里可以各有一个名为 `intro` 的片段，因此每一步都从上一步找到的行继续。最后核对剩余的字段名，避免把同一行内的其他引用当成目标。

```c
const char *path=c->text(c->get(c->request,"path"));
CTV track=ct_path_row(c,values,&path,"tracks");
CTV clip=ct_path_row(c,track,&path,"clips");
if (!clip || strcmp(path,"/source")) return c->fail(c,"找不到指定片段的来源");
```

Zig 的 `Call.pathRow` 调用打包时从同一份 C 头翻译出的函数。下例在 `ct_locate(raw: *ct.CT, values: ct.Value)` 内使用。

```zig
const c = ct.Call{ .raw = raw };
var path = raw.text.?(c.get(raw.request, "path"));
const track = c.pathRow(values, &path, "tracks");
const clip = c.pathRow(track, &path, "clips");
if (clip == null or !ct.equal(path, "/source")) return c.fail("找不到指定片段的来源");
```

传入单个数组字段名。成功后游标指向下一段开头的 `/`，路径刚好结束时指向结尾的空字符。字段不匹配、行已删除、数字下标或上一步为空时返回空值，游标保持原位。函数只读当前调用中的逻辑值，不读取上游，宿主自动核对所选行。时间、分支和坐标仍由引用者计算。

## 导航与现场

[现场](ViewFiles.md)保存取景，引用路径决定从哪里进入。每次进入先由引用者定位，再用完整路径查显式绑定，找不到才按目标选择。恢复选定现场的工具和取景，本次映射的位置、指定成员与实际走过的父层优先。原位返回沿本次保存的父层还原，只有同步返回才调用反向映射。重新排序后沿稳定键解析，若目标改指则报告断点。临时 locate 和 observe 不写入现场。
