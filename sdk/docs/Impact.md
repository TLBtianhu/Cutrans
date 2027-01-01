# 查找处理插件和验证改动范围

同一份分轨可以被两个混音台引用。想知道「把人声调低 6 dB，会影响另一份混音吗」，先查引用，再按那份混音的请求取样，最后在草稿上试改。引用关系不随播放位置改变，实际读到的轨可以随请求改变。即使读到了人声，混音台也可能把它送进一条静音的总线。

## 从来源找可用的插件

```python
options = c.call("capabilities", space=s, id=tracks_id)
for port in options["consumers"]:
    print(port["plugin"], port["path"], port["format"], port["insertable"])
```

`id` 是已有来源合成的编号。可传 `revision` 核对当前修订。返回的 `id`、`revision` 和 `format` 分别标明来源、查询修订和来源的投影格式。宿主按该空间的安装版本和启用状态查声明，排除依赖不全的入口。查询不创建合成、不取样，也不把候选包写进作品。

- `editors` 是能编辑该来源的完整编辑器标识，顺序同 `editors` 命令。调整界面设置只影响相应视图。
- `players` 是能呈现该投影的播放器包名。播放器不会产生新的作品引用。
- `consumers` 每个可接收这一格式的逻辑 `ref` 字段占一行。行中的 `plugin` 和 `title` 是合成包名和显示名，`format` 是该合成的**输出**格式。`path` 是声明位置，数组元素写成 `*`，例如 `/tracks/*/source`。写入时须按实际对象换成稳定路径。`required` 表示该字段是否必填。`forwards` 列出通过该字段原样发布的公开集合名。

例如给分轨加一级处理，候选中可以有这样一行。

```json
{"plugin":"ct.multitrack.insert","title":"分轨插入效果","path":"/source","format":"ct.multitrack","required":true,"forwards":["tracks"],"insertable":true}
```

`insertable` 表示能否把该输入用作同格式处理的入口。它须是顶层引用，输出与来源同格式。格式有公开集合时，处理包须从这个输入沿用全部集合，见[集合发布](Projection.md)。例如上面的包声明 `"publish":{"tracks":{"source":"/source"}}`，所以插入后原有轨键仍能使用。把分轨混成单路音频的插件也能接收分轨，但不能代替原分轨来源。

这项判断只看声明。还要为其他必填参数提供值，在同一笔 `transaction` 中创建处理合成并把所选引用改指它。先传 `preview:true` 核对填好的值、成员绑定和图校验。提交时沿用检查过的修订和具体路径。不要按标题或同名轨自动换源。

## 找到可能受影响的所有引用

```python
graph = c.call("impact", space=s, id=tracks_id, revision=options["revision"])
for edge in graph["references"]:
    print(edge["id"], edge["path"], "引用", edge["from"])
```

`impact` 从 `id` 出发，逐层查谁引用了它。可传 `revision`。返回查询的 `revision`、起点 `id` 及两张表。

| 数组 | 每行含义 |
| --- | --- |
| `nodes` | 每份合成一行，包含 `id`、`plugin`、`title` 和从起点算起的最短引用层数 `depth`。起点本身为 0，直接引用者为 1 |
| `references` | 每个引用位置一行。`id` 合成的 `path` 指向 `from` 合成。`label`、`field` 是所在行和字段的显示提示，可为空 |

一次引用和另一次引用即使拥有相同的两端，也各有一条记录。有稳定键的行使用 `/@键` 路径。两条路径汇合到同一合成后，上层引用只列一次。只跟随作品保存的非空 `ref`，不看文件夹、视图、旁通开关或这一次取样的分支。要列出上游和它的其他直接使用者，仍可用 `read(references=True)`。

若只准备替换其中一处来源，传这处引用的**所属合成号**和 `path`。例如在分轨处理合成上查 `impact(space=s, id=insert_id, path="/source", revision=graph["revision"])`。起点变为 `insert_id`，回复另含 `affected` 数组，列出本合成和下游通过这处引用选定的成员。数组有稳定键时须写键，无键时按位置写并带当前修订。

```json
{"id":12,"path":"/track","value":"voice","collection":"tracks","source":9}
```

这行表示 12 号合成的 `/track` 当前选择了直接来源 9 号合成中 `tracks` 集合的 `voice`。如果 9 号合成把该集合从 `/source` 原样传过来，替换这个输入也会影响这条选择。查到相同键不表示已经确认新对象，应核对新目录，再把要保留或修改的选择和换源操作一起提交。`affected` 只列非空的作品成员选择，不含临时视图。

## 用同一请求对照试改

假设 `tracks_id` 是 `ct.tracks` 合成，音轨的稳定键为 `voice`，`mix_id` 是引用它的混音台。这里取第 2 秒起、采样率 48 kHz 的 960 帧，也就是 20 毫秒。

```python
request = {"t": 2, "rate": 48000, "frames": 960}
trial = c.call("preview", space=s, revision=graph["revision"],
    id=tracks_id, patches=[{"op":"replace","path":"/tracks/@voice/db","value":-6}],
    target=mix_id, request=request, stats=True, compare=True)
print(trial["id"], trial["comparison"]["changed"])
for report in (trial["comparison"]["beforeStats"], trial["stats"]):
    print([(step["id"], step["request"]) for step in report["samples"]])
    print("记录是否截断", report["truncated"])
```

- `id` 决定补丁写到哪份草稿。`target` 决定从哪份合成读回投影，省略时等于 `id`。可以另选一个没有引用关系的合成做对照。`request` 按目标格式解释，跨层请求仍由引用者生成。回复中的 `id` 是取样目标，`preview` 为真，取到的内容是应用补丁后的投影。试改遵循 `patch` 的合并与整图校验，不提交、不产生撤销项。
- `stats:true` 在回复的 `stats.samples` 中列出草稿实际触发的[投影取样](Runtime.md#核对一次观察实际取了什么)。只查目录不会产生投影取样。记录被截断时，未出现的合成不能据此排除。单独检查已提交版本可调用 `observe(stats=True)`。
- `compare:true` 额外在同一基准修订上，用同一目标和请求先算一次未改内容。`comparison.before`、`comparison.after` 是两次原始投影的 SHA-256 内容摘要，`comparison.changed` 是两者是否不同。同时开启统计时，`comparison.beforeStats` 给出未改内容的取样记录。对比过程中若作品修订发生变化，重新取当前修订再试。

摘要按值类型、标量、数组次序、对象键和值以及原始字节计算，忽略对象字段排列顺序。图像在编码前比较 RGBA，声音比较原始 PCM、声道数和时延。结果含无法按值比较的私有资源时返回 `UncomparableProjection`，可选择能给出音频、图像或普通数据的下游合成。一次相同只说明这个请求下的输出相同。换时间、换轨或换区域须另取样，不能据此删掉作品里的引用。

## 同一次预演里查看两份内容

要听改动前后的人声，在上例的 `compare=True` 旁加 `includeBefore=True`。这样会多交付一次内容。不加这个选项仍能看到试改结果和变化摘要。单独用 `preview` 时，`includeBefore=True` 必须配合 `compare=True`。

```python
trial = c.call("preview", space=s, revision=graph["revision"],
    id=tracks_id, patches=[{"op":"replace","path":"/tracks/@voice/db","value":-6}],
    target=mix_id, request=request, compare=True, includeBefore=True)
before = trial["comparison"]["original"]
assert before["revision"] == trial["revision"]
assert before["id"] == trial["id"] and before["request"] == trial["request"]
import base64
original_wav, trial_wav = [base64.b64decode(side["audio"]) for side in (before, trial)]
```

两份内容来自同一修订，分别在已提交的图和通过校验的草稿上求值。直接读这次返回的结果，不用再调用一次 `observe`，也没有需要保存的草稿编号。要一次验证多步改动，用 [transaction 的取样预演](Transactions.md#取样预演)，把它返回的 `sample` 当作这里的 `trial`。

两侧都按目标投影的交付方式读取。普通数据读 `value`，字节读 `bytes`，私有格式只给出公开的 `summary`。需要看实际画面或声音时选能交付图像或声音的目标。桌面直接使用内存里的像素与样本。外部客户端读 `image` 和 `audio` 需要相应的 [PNG、WAV 编码服务](Codecs.md)。音画投影如果支持分信号，可在 `request` 中只请求需要的信号。
