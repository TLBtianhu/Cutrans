# 0.49 编辑状态文档

CUT 和 VIEW 都是 UTF-8 JSON。CUT 的 plugin、title、values 描述作品。VIEW 描述一份视图的可复用数据，不分配合成编号，也不参与投影求值和作品撤销。只有绑定文件的视图自动保存。未绑定的视图随空间释放。环境导出不包含个人视图。使用 [工具声明](Tools.md) 中的 view.* 操作，无须提供文件读写回调。

## 从视图进入现场

空间、观察者、viewId 选中一个具名视图，连接可以随时重新挂接。其内部的 entry 是稳定名称。view.entries 返回 active、entries 数组（每项含 entry 和 target）和 bindings。创建视图或首次直接切换到新目标时自动建立现场。默认优先使用该目标的显式绑定，否则使用该目标最早保留的现场。view.store 复制当前现场并激活新副本，不改默认绑定。view.recall 恢复它最后的导航。需要同时显示正面和侧面时，用两个 viewId 分别打开独立副本。

```python
k = dict(space=s, observer="author", viewId="work")
c.call("view.create", **k, id=i)
front = c.call("view.entries", **k)["active"]
c.call("view.store", **k, entry="side")
c.call("view.update", **k, position={"station":"A3"})
c.call("view.bind", **k, entry="side")
c.call("view.recall", **k, entry=front)
v = c.call("view.read", **k, entry="side")
assert v["document"]["position"]["station"] == "A3"
```

view.bind 只接受同目标的现场。沿引用进入后传 via=true，绑定本次从外到内的完整路径。相同目标允许多条路径共用同一现场。取消时附 unbind=true。view.forget 只删非当前现场及关联绑定。直接切换合成与 nav.enter 的区别见[定位](Location.md)。进入时沿用本次导航，不能把上一次的父层带过来。

## 文件与单个现场

.view 外层保存文档身份 uid，改文件名不改变身份。entries 是按名索引的对象。bindings 每项含 target、entry，可带 via 数组，每层只写 target、path、source。路径使用稳定行键。最小文件示例如下。

```json
{"kind":"view","uid":"b865213c-dd6d-4254-99b4-ce7990027daf","environment":"febded32-18e9-4651-b672-534abb442157",
 "active":"side","entries":{"side":{"target":1,"position":{},"states":{},"editors":{},"trail":[]}},
 "bindings":[{"target":1,"entry":"side"}]}
```

view.read 返回一个现场，附环境标识。省略 entry 即当前现场。view.write、view.patch 和 view.batch 每项也可以指名修改非当前现场，不切换显示。现场的目标由创建和导航决定。令牌只约束本现场，其他现场的变化不会令它过期。离线改文本时编辑 entries 下对应的对象，环境只在最外层记录。

下例省略了可选项。target 是本环境合成号，environment 是 environment.json 内的 id。空白目标用 0。position 交给插件解释。focus 指定列表路径和稳定键。states 每项存放一个已声明类型的实例。editor 是当前编辑器全名，editors 按全名保存私有设置。展开后的共享字段只写在 states 内。编辑器内映射到主选择的字段也以 focus 为准。读取具体编辑器当前使用的完整值仍用 state.view.settings。

```json
{
  "environment":"febded32-18e9-4651-b672-534abb442157",
  "target":1,
  "position":{"t":36},
  "focus":{"path":"/tracks","keys":["picture"]},
  "states":{"timeline":{"type":"ct.timeline/range","value":{"first":33,"span":15.799}}},
  "editor":"ct.edit.editor/timeline",
  "editors":{"ct.edit.editor/timeline":{"tool":"移动","bpm":138,"showBeats":true}},
  "trail":[]
}
```

编辑器用 `member` 保存选择时，`sources` 按编辑器全名、引用路径和集合名记录来源。下例中的 `/input` 指向 7 号，7 号沿用 5 号的 tracks，5 号又沿用 2 号的 tracks。数组按实际经过的合成编号排列。直接发布目录时只有一个编号，未连接时写 `[0]`。不同集合可以沿用不同的来源，须分别记录。

```json
{"sources":{"lab.mix/strip":{"/input#tracks":[7,5,2]}}}
```

`trail` 从最外层到直接父层排列，每层保留自己的目标和视图字段，以 path、source、mapped、request、hit 记录具体引用与进入依据。request 或 hit 含成员时，该层还分别记录 `requestSources` 或 `hitSources`，从成员所在的一侧到最终发布者列出合成编号。跨环境打开要为每个编号提供映射。只要中间某层改指，即使新目录有同键成员，也不能接手旧选择。[逐层进入](Location.md#逐层进入沿用的目录)时只有拥有该行的合成使用本地 focus。

returnEntry 记录进入该来源之前的现场名。返回时沿本次快照还原。若父现场被另一个入口修改、删除，或者导出子集未带它，返回的快照落到新现场，避免抹掉其他人的改动。引用若改指，不能沿另一条同名引用继续。文档不包含 space、窗口号、连接、generation、正在拖动的草稿、观察号、纹理或播放线程。

## 同一份文本经三个入口修改

```python
# c 是 SDK Client。先 open 得到空间 s。下面的 i 是本环境中的实际合成号。
key = dict(space=s, observer="author", viewId="work")
c.call("view.create", **key, id=i)
v = c.call("view.read", **key)
doc = v["document"]
doc["position"] = {"station":"A3"}
c.call("view.write", **key, document=doc, token=v["token"], preview=True)
c.call("view.write", **key, document=doc, token=v["token"])
v = c.call("view.read", **key, path="/position")
assert v["value"]["station"] == "A3"
c.call("view.patch", **key, token=v["token"], patches=[
    {"op":"replace","path":"/position/station","value":"B4"}])
c.call("view.save", **key, name="work")
c.call("view.remember", space=s, items=[dict(observer="author",viewId="work")])
c.call("view.flush")
```

view.read 返回 document 和 token，传入 path 则只回 value 和版本等元数据。token 覆盖整份现场，包含私有设置。修改后重读。版本过期返回 StaleView。沿用 CUT 的 JSON Patch 写法。view.batch 在一个空间接收 changes 数组，每项写 observer、viewId、token、patches，不能重复指向同一现场。整批检查通过才提交。preview=true 仅检查。手势未结束时返回 GestureInProgress。请在松手或取消后重新读取。日常 GUI 和 MCP 只改位置、选择及范围仍可调用 view.update。修改任何纯视图字段都不增加作品修订。

view.saved 列出 names，提供 name 则读磁盘 document。文件在用户根目录 Views/<name>.view，name 是不带扩展名的单个文件名。关闭写入该文件的运行时后，可用文本编辑器直接修改，再通过 view.open 校验加载。运行中建议用 view.write 或 view.patch 提交，不从外部覆盖在写文件。自动保存异步合并，view.flush 等待后台写完，退出前先确认成功。强制结束只保证最近一次成功落盘的完整文档。文件改变后自动保存不得覆盖外部文本。

## 分发和恢复

- view.save 默认将整个视图绑定到文件。另存副本使用新 uid。只想导出部分现场时给出 entries 名称列表和 autosave=false，未选中的绑定也会去掉。autosave=false 只导出一份副本。已存在的其他文件需显式 replace=true。同一个运行时内只允许一份视图自动保存到该文件。跨进程写入会核验旧文本的摘要。发生 ViewFileChanged 时，先换名保存当前内容，再检查外部改动。给临时视图另取 name 即可保存新副本。
- view.open 传入新的 space、observer、viewId 和已存 name，默认创建独立副本，明确 autosave=true 才续写原文件。跨环境时通过 mapping 给出旧合成号字符串到新编号的映射，勿按同名对象猜测。通用设置用 view.save 的 template=true 导出，去掉具体环境、目标、位置、选择、导航和对象引用，在另一环境用 view.open 的 id 指定合成。模板只作副本，文件为 kind=template、uid 和 settings。分享时单独复制 .view 文件。
- view.remember 只记住主动选定、已绑定文件的视图，items 的第一项是主视图。传空列表清除。按环境标识与本机 profile 区分，默认 local，记录位于 Settings/resume.json。后台观察、临时挂接都不改变它。profile 只用于命名，不涉及权限。
- 终止整个进程后，先 open 目标环境获取新 space，再调用 view.resume(space=新空间, profile="local")。按顺序返回 views 与 warnings。同一观察者和视图名的活动实例优先，恢复不能覆盖正在编辑的实例。只想接手一个正在运行的视图时用 view.attach。多窗口共享同一视图时只恢复一份数据，再由每个窗口分别挂接。
- 失效选择不转交下一行，失效路径停在可确认的父层，缺失编辑器或类型应给出提示。缺包后允许继续编辑可用字段，自动保存须保留无法解释的原值。若引用或选择已经失效，恢复时解除自动保存，避免覆盖原文。错误可单独处理，不妨碍打开作品。


## 复核与冲突

view.open 返回挂接信息和 warnings。view.read 和 view.list 中的 name 表示当前自动保存的文件。恢复记录按 uid 识别文件，name 仅帮助查找。在进程关闭后改名即可。相同 uid 存在多份时不猜测，另存副本应使用 view.save。缺件时，原文保留，当前编辑器只使用可解释的字段。按 warnings 中的 path、code、subject、preserved 定位缺失内容。补齐后重新打开或取回现场。引用失效时先检查具体父层，保留原文件。多份视图同时编辑时，各份 token 独立。下例让同一观察者的两个视图一起改位置，保留各自的取景。

```python
changes = []
for vid in ("work", "overview"):
    k = dict(space=s, observer="author", viewId=vid)
    v = c.call("view.read", **k, path="/position")
    changes.append(dict(observer=k["observer"], viewId=vid, token=v["token"],
        patches=[dict(op="replace", path="/position", value={"station":"B4"})]))
c.call("view.batch", space=s, changes=changes, preview=True)
c.call("view.batch", space=s, changes=changes)
```

批量提交保证内存里全成或全败。绑定的文件各自原子替换。进程在写盘中途被强制结束时，部分文件可能仍是上一次保存的版本。用 view.flush 确定整批都已落盘。恢复列表只在明确调用 view.remember 时更新。
