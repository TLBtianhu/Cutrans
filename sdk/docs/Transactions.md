# 一次接好几层合成

用 `transaction` 把新建、复制、改参数和改指合成一笔作品修改。适合在一次引用中插入处理，或者给一条路径上的几层分别做副本。只有现成合成的字段要改时，也可以用 [patch 或 batch](Objects.md#并发写入)。

## 只改一处画面

假设 3 号原画有键为 `eye` 的图层。5 号「画布静帧」从原画取图。9 号「多轨剪辑」的主轨上有两个片段引用 5 号。现在只想让开场片段中的眼睛右移 8 像素，并继续接收将来对原画的修改。

先读开场片段的引用和作品修订。沿这条路径再读静帧的来源，核对原画的公开图层键。下例中 `c` 是 [Python 客户端](../client.py)，`s` 是已打开的空间。示例假定以上三个合成及相应插件已经存在。

```python
path = "/tracks/@main/clips/@intro/source"
edge = c.call("read", space=s, id=9, path=path)
rev = edge["revision"]
assert edge["value"] == 5
still = c.call("read", space=s, id=5, revision=rev)["value"]
assert still["source"] == 3 and still["layer"] == ""
layers = c.call("catalog", space=s, id=3, collection="layers", revision=rev)
assert any(row["$id"] == "eye" for row in layers["items"])

steps = [
    {"op": "create", "as": "shift", "plugin": "ct.layers.adjust",
     "values": {"source": 3, "adjustments": [
         {"layer": "eye", "x": 8, "y": 0, "opacity": 1}]}},
    {"op": "copy", "as": "frame", "from": 5, "title": "开场静帧"},
    {"op": "rebind", "id": "frame", "path": "/source", "from": 3, "to": "shift"},
    {"op": "rebind", "id": 9, "path": path, "from": 5, "to": "frame"},
]
plan = dict(space=s, revision=rev, steps=steps)
trial = c.call("transaction", **plan, preview=True)
for comp in trial["edits"]:
    print(comp["id"], comp["title"], comp["values"])
```

预演会检查整张引用图、成员、素材、参数和插件约束，返回这次涉及的合成草稿。它不改作品、不保存、不占用环境编号，也不创建撤销记录。可以就此停止。要采纳时，原样发回同一份步骤和读取时的修订。

```python
done = c.call("transaction", **plan)
frame = done["ids"]["frame"]
assert c.call("read", space=s, id=9, path=path)["value"] == frame
assert c.call("read", space=s, id=frame, path="/source")["value"] == done["ids"]["shift"]
# 要撤销整笔时，先确认它仍是最新修订
c.call("undo", space=s, revision=done["revision"])
```

开场现在依次引用新静帧、图层调整和原画。另一个片段仍引用 5 号。原画上的修改会传到两处，后来只改 5 号的取样区域就不会改动副本。撤销恢复开场原来的引用，同时移除两个新合成，已经分配过的编号不会再发给别的合成。

## 字段和步骤

`space`、`revision` 和非空数组 `steps` 必填。`preview` 默认为 `false`。每一项用 `op` 指定操作。

| op | 必填参数 | 可选参数 | 作用 |
| --- | --- | --- | --- |
| `create` | `as`、`plugin` | `values`、`title` | 建立合成，未提供的字段按 Schema 补齐，无自动搭线 |
| `copy` | `as`、`from` | `title` | 取基准修订中一份合成的完整逻辑，保留内部行键、素材与上游引用 |
| `patch` | `id`、`patches` | | 按顺序执行 [JSON 补丁](Objects.md)，同一合成可以分几步修改 |
| `rebind` | `id`、`path`、`from`、`to` | | 核对 `path` 指向的合成号仍是 `from`，只把这一处 `ref` 换为 `to` |

- `as` 是本次请求内唯一的名字，用 1 至 64 个 ASCII 字母、数字或下划线，首字符不能是数字。`from` 总是基准修订里已有的合成号。`id` 和 `to` 可以使用已有合成号，或前面创建的名字。可重排的对象行在 `rebind` 路径里用 `@键`。
- 在 `values` 或补丁的 `value` 里，给 `ref` 字段写 `{"$ref":"shift"}` 就能引用本次新建的合成。只有声明为 `ref` 的位置接受这种写法。最终写入作品的仍是数字编号。引用中的非零数字必须对应基准修订里已有的合成或素材，Schema 补入的默认值也遵守这一条。普通整数和行键按原义解释。
- 补丁读取前面步骤留下的草稿。给新合成中尚未填写的字段赋值用 `add`，已有的字段用 `replace`。完成所有步骤后再按最终结果校验，因此可在同一笔中换掉来源、选好成员、补足参数。副本取自基准修订，前面改过原合成时也一样。
- 返回的 `preview` 表示是否预演，`revision` 是预演所对照的当前修订或正式提交后的修订。`ids` 把新名字映射为合成号，`edits` 每个目标只有一份最终的 `id`、`plugin`、`title`、`values`。预演中的新编号和自动生成的行键都是暂定的，正式提交以正式回包为准。

## 取样预演

沿用上面的 `plan`，可在同一次预演中核对结构和实际内容。选一份已经存在的合成作为 `target`，比如最终看到画面的 9 号剪辑。这里假设开场覆盖第 0.25 秒。

```python
review = c.call("transaction", **plan, preview=True, target=9,
                request={"t":0.25, "signal":"image", "width":640, "height":360},
                includeBefore=True)
sample = review["sample"]
before = sample["comparison"]["original"]
print(sample["comparison"]["changed"], before["request"], sample["request"])
original_png, trial_png = before["image"], sample["image"]
```

只传 `preview=True` 时检查结构，不为对照取样。加上 `target` 时，为同一目标在当前内容和最终草稿上各取一次投影。返回的 `sample` 与 [preview(compare=True)](Impact.md#同一次预演里查看两份内容) 结果同形，含试改后的内容和两份摘要。可选 `includeBefore=True` 同时交付原内容，`stats=True` 记录两侧实际读到的投影，`request` 只填目标格式声明的字段。新合成在原图里还不存在，应选引用它的已有合成来核对。

`target` 只用于预演。其余三个取样选项要求同时给出 `target`。换时刻时用同一计划重新预演。提交时只传 `plan`，不带任何取样选项。预演中发生并发修改或取样失败时，不能把旧内容当作这个修订的结论。

## 换来源时保留同名成员

如果 5 号原先就只取 `eye`，上例中静帧副本的来源变了，原来的选择需要确认。核对新来源确实有这个成员、这次仍要选它后，在步骤里增加一项。

```json
{"op":"patch","id":"frame","patches":[{"op":"replace","path":"/layer","value":"eye"}]}
```

逐项指定要保留的非空选择。一个字段的确认只属于这个合成、这行和这个成员路径。替换整行、整张表或只写 `rebind` 都不能确认那些成员。可以换选别的有效键，允许留空时也可以清空。中间层沿用上游目录并更换了来源时，即使下游的直接引用号没变，也要核对受影响的选择。缺少确认会返回 `RebindRequired`，可以修订原步骤后再次预演。

## 预演和提交之间有人动过作品

宿主把基准修订上的修改与当前作品按[对象与字段](Objects.md#并发写入)合并，再检查合并后的完整引用图。例如另一位作者调了主轨音量或重排片段，开场改指仍能按键找到原对象，并保留新音量和顺序。复制读取了原合成的完整内容，原合成已经改变时需重新核对。改指处换了来源、同一字段出现不同新值、旧修订已无法读取或新的依赖形成环时，整笔拒绝。保留用户输入，重新读取受影响的位置后再决定如何提交。预演不会锁住任何对象。
