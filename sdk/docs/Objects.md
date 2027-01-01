# 对象、选择与事务 · ABI 49

普通数组按位置解释。音频采样、坐标、矩阵不需要键。需要独立移动、选择或修改的行使用对象数组。以下是合成包 `desk.timeline` 清单中的两个字段。轨道和片段存入作品，当前高亮的轨道和片段只存入编辑视图。

```json
{
  "schema":{"type":"object","fields":{
    "tracks":{"type":"array","identity":true,"label":"name",
      "items":{"type":"object","fields":{
        "name":{"type":"string"},
        "gain":{"type":"number","default":1},
        "clips":{"type":"array","identity":true,"items":{"type":"object","fields":{"start":{"type":"number"}}}}
      }}}
  }},
  "editors":{"main":{
    "target":"desk.timeline","title":"时间线","as":"image","pointer":true,
    "schema":{"type":"object","fields":{
      "track":{"type":"local","target":"/tracks"},
      "clip":{"type":"local","target":"/tracks/{track}/clips"}
    }}
  }}
}
```

- identity 只用于对象行。每行有宿主保管的字符串 `$id`，在当前数组内唯一，匹配 `[A-Za-z0-9_-]{1,64}`。它跟随行保存，重排和改名不变。label 可选，填写行内字符串字段名，界面按 1 起显示顺序及名称。行键不占环境发号机。数组内部仍从 0 索引。
- 新行可以省略键，提交时宿主分配。预置数据中需要引用时可提供显式键。修改、移动用 clone 保留原键。复制、拆分出的新行去掉键，例 `c->put(c,tail,"$id",NULL)`。CUT 中保留已有键。换键表示删除后另建。不要复用已删除行的键。
- 合成的 `schema`、`editors.<键>.schema` 和动作的 `args` 都可声明 `local`。值为目标行的键，空字符串表示无，逻辑或动作中必选时写 `required:true`。目标从该合成逻辑根起算，花括号引用同一对象内另一项 `local` 的值。例如 `track` 为 `piano` 时，`clip` 只能选择这条轨道上的片段。逻辑和动作禁止悬空引用，观察者的失效选择会清空。
- 若用 `local` 表示父部件，父部件改名后子项仍指向原对象。作为[公开层级](Contract.md)发布时，父键必须指向同一数组，根节点为空串，父子关系不得成环。其他业务约束由插件校验。跨合成时用 `ref` 指定来源，用 `member` 选择[公开集合](Projection.md)里的行。
- 用 `c->byKey(c->get(values,"tracks"),c->text(c->get(view,"track")))` 按键取行。找不到时返回 NULL。点选时把行的 `c->get(row,"$id")` 放回视图字段。切勿将 local 当作合成或素材引用。视图里的 local 必须可以清空。只用于编辑的选择不会随合成分发。
- 读取和补丁支持 `/tracks/@piano/gain`。这是对象键 piano 的增益。嵌套可写 `/tracks/@piano/clips/@intro/start`。数字路径根据提交携带的原始修订解释。添加在数组末尾用 `/tracks/-`，替换或移除可按键寻址。数字序号和标题都不作持久标识。

## 读哪一行

假设 `tracks` 的两行依次是 `piano`、`bass`，另一位作者把它们互换。每次调用只看到自己开始时的快照。运行时复核结果时，按调用实际读过的内容判断是否仍适用。

| 读法 | 本次读取的依据 | 换序后 |
| --- | --- | --- |
| `c->get(c->byKey(rows,"piano"),"gain")` | 当前数组中存在 `piano`，且它的增益保持原值 | 仍可用。删除这条轨道或改动它的增益需要复核 |
| `c->get(c->at(rows,0),"gain")` | 第 0 行的身份和增益 | 换成 `bass` 后要复核，即使两行增益相同 |
| `c->byKey(rows,"voice") == NULL` | 当前数组中缺少 `voice` | 换序不影响。新增该键会让前提失效 |
| `c->count(rows)` | 行数 | 行数不变仍可用 |

只读快照里的身份数组可在多次调用、多个视图之间共用键到位置的索引。修改旁边的字段时，未变的数组可继续用原索引。增删或重排时，新快照按新顺序查找，仍在计算的旧快照保留自己的对应关系。嵌套数组各自查找，同名的 `intro` 不会跨轨道匹配。索引由运行时管理，不写入 CUT，插件也不要跨调用保存行号或借来的 CTV。自己的可写副本发生结构变化后，再按键查询会查看该副本的当前内容。

## 菜单如何找到对象

打开“视图参数”后，轨道菜单列出目标合成的 `values.tracks`。选择 `piano` 后，片段菜单根据视图里的 `track` 把路径展开为 `/tracks/@piano/clips`。如果把这两个选择写在动作参数 `args.pick` 中，`{track}` 就取 `args.pick.track`。根上的同名字段不会参与。多选且上级不同的行没有共同的片段菜单。

轨道 `piano` 和 `bass` 可以各有一个键为 `intro` 的片段。菜单切换轨道时会在同一笔编辑里清空原片段和更深的选择。动作表单可继续填写，执行时才校验必选项。视图修改只属于当前观察者和窗口，删除目标后，失效的选择会清空，缩放和工具不变。改名或重排不影响选中。

通过 `view.settings` 或 `ct_interact` 提交完整视图时，如果要从钢琴切换到贝斯，请一同清空 `clip`，再选贝斯的 `intro`。保留不变的子键可能指向另一行，宿主会返回 `RebindRequired` 和该字段的路径。目标不存在时会返回 `DanglingLocal`。

如果这两个选择本身是作品逻辑，例如合成中另有一个 `pick` 对象且 `clip` 必选，需在同一次提交里指定新的父子键。下例用 `replace` 明确选择贝斯的同名片段，即使旧的 `clip` 也写作 `intro`。只替换父键、整段覆盖 `pick` 或提交完整 `values` 都无法表达这次同键重选。

```python
pick = c.call("read", space=s, id=i, path="/pick")
c.call("patch", space=s, id=i, revision=pick["revision"], patches=[
    dict(op="replace", path="/pick/track", value="bass"),
    dict(op="replace", path="/pick/clip", value="intro"),
])
```

跨合成的 `ref` 菜单按格式和引用图过滤，`asset` 菜单列出当前环境的素材。两者都显示编号和标题，保存编号。切换 `ref` 时需处理依赖它的 `member`，可选项来自该来源公开的[投影目录](Projection.md)。列表里未指定 `label` 的对象用列表标题和序号显示。自定义布局首次打开时，若首个列表只有一个对象，窗口会选中它。手动清空后会保持为空。

## 并发写入

```python
a = c.call("read", space=s, id=i, path="/tracks/@piano/gain")
c.call("patch", space=s, id=i, revision=a["revision"],
       patches=[dict(op="replace", path="/tracks/@piano/gain", value=0.8)])
```

用 `read` 记住 `revision`。提交 patch、write 和 batch 时携带该修订，宿主据此比较原内容、拟提交内容、最新内容。write 提交完整 values，batch 的 revision 在外层。原修订不可用时重新读取。桌面运行时通过公开事务入口提交，不要在外部覆盖磁盘上的环境文件。

要同时新建并接好几层合成，用 [transaction](Transactions.md)。用事务内的名字指定新对象，`preview:true` 可以先核对完整草稿。新建、复制、改指和参数调整可以一起撤销。

不同字段可合并，目标已经是希望的值时不产生重复修订。重排后按键跟随。目标被删除、两个不同的新值、无法确认的结构性变化都要核对。请保留输入，按错误路径读取当前值。普通数组整体核对。最终逻辑仍须通过 Schema、引用及插件校验。一次提交整体成功或失败，撤销和重做按环境的提交顺序执行。

## 计算前提

宿主自动核对本次调用取用的逻辑、投影和素材。按键选行用 `byKey`，这样其他人重排行时仍能操作同一行。以下动作假设 `tracks` 为身份数组，`args.track` 为 local。读取原增益再加一，若另一人同时改了原增益，这次计算就需要复核。

```c
const char *key = c->text(c->get(args, "track"));
CTV rows = c->get(values, "tracks"), old = c->byKey(rows, key);
if (!old) return c->fail(c, "请选择轨道");
CTV row = c->clone(c, old), next = c->clone(c, rows);
c->put(c, row, "gain", c->num(c, c->number(c->get(old, "gain")) + 1));
c->setByKey(c, next, key, row);
CTV result = c->clone(c, values);
c->put(c, result, "tracks", next);
return result;
```

- `byKey` 同时记录未命中。替换时在可写数组上用 `setByKey`，新行保留原键。增删行用正常的数组操作。
- 只有顺序有意义时才用 `at` 或 `ct_index`。按下标访问会关注当前位置的对象，`count` 依赖数量，`key` 依赖字段目录。按条件选取一组行用 `c->selectKeys(c,"/tracks",query)`，宿主核对入选键与相对顺序。读取 local 或 member 时，相关上级选择与来源一同核对。
- 浅复制未改动的同路径草稿字段，可按修改差异合并。直接转交给投影的原始对象会保留来源依赖。转换整棵树给 Foundation 会实际读取全部内容，优先取需要的字段再转换。
- 后台任务的预览与采纳都会复核输入。只读当前调用提供的资源，不要跨调用保存借用的指针。动作并发创建素材时，宿主按 asset 类型修正暂存编号，普通数字不受影响。

## 找到校验失败的字段

用 `write` 提交完整 CUT、用 `patch` 改一个字段，或在桌面提交表单时，都要按同一份 Schema 校验最终值。校验失败不会提交半笔。MCP 的 `err` 是错误名，`message` 给出出错字段的路径和可用的约束提示。Python 客户端从 `ToolError.payload` 读取这两项。

例如增益越界时，`err` 为 `AboveMaximum`，提示中可见 `/tracks/@solo/gain · 范围 -6 至 6 dB`。有稳定键的行用 `@键` 标识，换序后依然指向原行。普通数组、尚未分配键的新行以及键本身错误的行使用从零开始的位置。未提交的新行应在当前草稿里修正，不能拿它的位置去修改已经保存的另一行。

枚举提示给出可写入的数据值。依赖来源的选择应在确定上级后用 [`candidates`](#查询表单候选) 查询。提示面向阅读，程序请按错误名、当前 Schema 和候选结果处理，避免解析提示中的标点。插件自己的业务校验仍由插件说明原因。

## 查询表单候选

MCP 的 `candidates` 读取现有表单可选值，不会创建手势或提交编辑。必填 `space`、`id`、`path`。默认以当前合成的逻辑为表单根。指定 `editor` 的完整标识时，传入同一 `observer`、`viewId` 查询当前视图。查询动作参数则传 `action` 和草稿 `args`。这两种模式互斥。路径相对于所选表单，查询嵌套对象时优先写行键。

```python
# i 是上面 desk.timeline 的合成编号。先在当前视图选好 track。
options = c.call("candidates", space=s, id=i, path="/clip",
                 editor="desk.timeline/main", observer="alice", viewId="layout")
for item in options["items"]:
    print(item["value"], item["label"])
```

返回 `revision`、`kind` 和 `items`。把 `value` 原样用于编辑，`label` 只用于显示。ref 和 asset 为数字编号，local 和 member 为键，enum 按声明返回。可清空时会有相应的空值。需要跨次调用固定作品快照时传 `revision`。同一修订下，不同观察者仍可有不同选择。编辑器查询使用已保留的视图设置，不取进行中拖动的临时预览。候选按当前状态推导，整笔编辑提交时再次校验。跨字段修改可直接用 `preview` 试算。

重名、嵌套选择与来源字段 `scope` 见[候选的身份和显示](Names.md)。查已知键的值用 `read`，需要公开投影集合的名称、分组或筛选条件时用 `catalog`。插件内 C API 的 `selectKeys` 还会登记运算读取的对象与顺序。菜单查询不登记这些运算依赖。

## 试配一个新合成

先用 `create.plan` 检查引用、素材和成员能否接通。宿主用与桌面普通新建及检查器新增行相同的候选规则。试算只在草稿上完成，不发号、不保存，不从其他窗口偷取焦点。

```python
plan = c.call("create.plan", space=s, plugin="ct.track.extract", current=tracks_id)
print(plan["values"])  # 先核对 source 和 track
item = c.call("create", space=s, **plan)
```

`current` 是你希望沿用的来源号。只把它填入第一个未指定且投影匹配的顶层 ref。必填项按候选顺序补齐，先确定来源，再从该来源的公开集合选成员。没有必需的候选会报 MissingConnection。传入的 values 字段优先，包括有意置空的可选输入。不会猜测要建几行轨道或片段。自定义初始列表请用 values 给出。

计划包含当前 revision。提交前内容变化会拒绝旧计划。无需预览时可以直接 `create(..., autoConnect=True, current=tracks_id)`。普通 `create` 不自动搭线，不能单独传 current。后续修改仍按对象稳定路径和修订校验。

## 确认共同来源与复制改指

调用 `read` 时传 `references:true` 可在同一修订读取 `references` 数组。每个对象的 `id` 是引用者，`path` 是该引用在逻辑中的位置，`from` 是来源。结果只覆盖指向本合成或它直接来源的引用，按位置计数。同一合成里的两条轨道可以产生两条记录。要看更深的关系，使用对应合成编号再次读取。不要把普通整数当成引用。

例如第 9 号合成的一条轨道与其他位置共用第 3 号合成。改此轨参数就向 9 提交 patch，所有位置一起改就编辑 3。要单独改变这条轨道使用的原始内容，提交一次 create。

```json
{"space":"s1","plugin":"demo.scale","revision":25,"rebind":{"id":9,"path":"/tracks/@lead/source","from":3}}
```

插件名必须与来源相同。宿主复制该修订中第 3 号的逻辑，保留内部对象键、素材和上游引用，分配新合成号，且只将指定位置改指副本。可以给副本传 title。不要同时传 values、autoConnect、current。行使用稳定键。非 ref、来源不符、修订已变化时整笔拒绝。成功返回副本 id 与 revision，撤销一步恢复原状。

`create` 的 `rebind` 只产生未经修改的完整副本，因此该引用直接选择的成员可以保留。若还会改变下游沿用的目录来源，或要继续修改副本，使用 [transaction 逐项确认](Transactions.md#换来源时保留同名成员)。
