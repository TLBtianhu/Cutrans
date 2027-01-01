# 环境、空间和作品交接

要把整个环境交给另一台机器，用 `env.export` 导出目录，再用 `env.import` 导入。要把一组镜头放进正在编辑的环境，用 `env.copy`。前者保留环境中的全部编号和修订，后者在目标环境中分配编号，可一次撤销。

以下 Python 片段中的 `c` 是已连接的 [Client](../client.py)。路径传绝对路径。

## 在桌面上操作

进入编辑空间的「分组与素材」页。修改分组、增删素材和复制合成都能撤销。另存与导出只写新副本，不改变当前修订。

- 「文件夹」中选择已有组名，或点「新分组」输入名称。勾选一项立即加入，再点一次移出。右侧的箭头打开对应合成。
- 「素材」中选择文件后点「导入素材」。要取回原始文件，在左侧选中素材，选好新路径后点「导出原件」。
- 「跨环境复制」中先选左侧的来源，再勾选右侧的合成。点「复制所选合成」后会打开第一份新合成。另一窗口修改过源环境时，请重新读取来源再选。
- 「另存与导出」可按新名称保存到首页，也可以指定一个新的交接目录。对方缺少插件时，勾选「附带所需插件」。

## 从首页开始

`c.call("env.list")` 返回 `environments` 与 `spaces`。前者是按名称排序的磁盘环境列表，后者是本次会话中打开的空间。环境名是磁盘上的文件夹名，空间标识只在这次会话有效。

```python
c.call("env.create", environment="夜航")
space = c.call("open", environment="夜航")["space"]
draft = c.call("blank")["space"]
print(c.call("env.list"))
```

第一次打开时，返回的内容类似下例。列表中空间的顺序不固定。

```json
{
  "environments": ["夜航"],
  "spaces": [
    {"space": "s1", "environment": "夜航"},
    {"space": "s2", "environment": ""}
  ]
}
```

磁盘环境每次成功提交都会立即更新内存修订，随后由该环境的后台线程自动保存。同一环境同时只允许一个写入者。已有空间打开时复用该空间，另一个进程尝试打开会收到 `EnvironmentBusy`。

`blank` 返回的空间只有内存内容，环境名为空字符串。它支持合成、素材、分组及撤销重做。关闭该空间或结束进程后，内存内容随之丢弃。需要保留时，在关闭前用 `c.call("env.save", space=draft, environment="夜航草稿")` 另存为新的本地环境。也可以用下面的导出操作交给别人。

另存后仍在原空间编辑，后续提交不会写入副本。要继续编辑新环境，请从首页打开它，或调用 `c.call("open", environment="夜航草稿")`。已保存的磁盘环境也可以用 `env.save` 创建独立副本。

## 确认自动保存

一次提交成功后，后续读取和撤销操作都能立即取得这份修订。播放中的会话可在下一版声音准备好后切换。写盘较慢时，宿主会把尚未开始写入的多次修改合并成一次保存。正在写入的修订先完成，后续修订再写入，较旧的内容不会覆盖较新的内容。这不会合并撤销步骤。

```python
status = c.call("env.status", space=space)
print(status["revision"], status["savedRevision"], status["pending"], status["error"])
saved = c.call("env.flush", space=space)
assert saved["savedRevision"] == saved["revision"]
```

`env.status` 立即返回。`revision` 是当前内存修订，`savedRevision` 是最后确认写入成功的修订。两者有差距时 `pending` 为 `true`。写入失败时 `error` 给出最近一次错误，下一次成功保存后清空。空白空间没有自动保存目标，两种调用都返回 `savedRevision: null` 和 `pending: false`，应通过另存或导出保留内容。

分配新合成或素材编号时，磁盘环境先把下一可分配编号同步写入 `next`，再向调用方交付新编号。如果进程在作品保存前中断，重开后可能看到编号空缺。已经发放的编号不会分给另一个对象。只改增益、移动对象、撤销和重做都不会写入这个编号文件。仍在手势或后台任务中试用的暂存编号以最终提交回执为准。

需要另一个程序读取磁盘内容时，先在已绑定的空间上调用 `env.flush`。它会等待当前修订写入，如果上次保存已失败则重试一次，仍失败时返回错误。关闭空间也会等待保存，失败时空间保留，仍可编辑、导出到新目录或修复磁盘问题后重试。撤销和重做各自生成递增的新修订。正常结束 MCP 输入会等待保存。强制中断进程可能丢失还在排队的修改，重要操作后请等到 `env.flush` 成功。

## 交接整个环境

```python
from pathlib import Path

target = Path.home() / "夜航交接"
receipt = c.call("env.export", environment="夜航", path=str(target), includePackages=True)
print(receipt["revision"], receipt["packages"])
c.call("env.import", environment="夜航副本", path=str(target))
copy_space = c.call("open", environment="夜航副本")["space"]
```

导出时从 `environment` 和 `space` 中选一个。按名称可导出已关闭或本次会话已打开的磁盘环境。按空间可另存空白空间，例如 `c.call("env.export", space=draft, path=str(Path.home() / "草稿交接"))`。目标的父目录必须存在。导入要指定新的环境名。已有目标不会被覆盖，重复执行会收到 `PathAlreadyExists`。两种操作都返回 `environment`、`path`、`revision` 和 `packages`。

按空间或已打开的环境名导出时，宿主直接使用当前内存修订。即使自动保存还在排队，导出的合成与素材也对应同一修订。若本地写盘失败，仍可以把当前修订导出到另一个可写目录。

### 环境文件夹

磁盘上的环境和导出的目录是同一种写法。里面只有相对路径，整个文件夹可以直接打包、搬走、再放进另一个大文件夹的 `Environments`。

```
environment.json      环境标识、修订、对照表、分组
next                  下一个可分配编号，十进制整数和换行
Compositions/1.cut    每份合成一个 JSON 文本，文件名是编号
Assets/2.wav          素材原件，文件名是编号加标题里的扩展名
```

- `environment.json` 的 `format` 为 `cutrans.environment/1`。`compositions` 把编号对到该文本的 SHA-256，`assets` 把编号对到标题、字节数、摘要和 `file`，`plugins` 把包名对到所用版本的摘要。未被引用的合成和素材也随环境保留。
- 作品中有非空 `member` 时，环境表还会保存 `memberOrigins`。它按合成号和「稳定字段路径#成员键」记录[来源链](Origins.md#关闭后改合成文本)的 SHA-256 摘要，由宿主随合成文本一起更新。不要手改环境表。
- 合成文本含 `plugin`、`title` 和 `values`，编号只写在文件名里。Cutrans 没有打开这个环境时，可以用其他工具修改它。下次打开时照插件的声明检查，合格就记成一次新修订，不合格则拒绝打开并指出是哪个文件，内容原样保留。
- `next` 丢失、格式损坏或不大于已有编号会导致打开失败。
- 素材是未经改动的原始字节。浏览未打开环境的合成标题不会读取素材。打开空间时检查路径、文件类型、长度和摘要写法，建立只读映射。首次读取映射数据前核对整份内容的 SHA-256。跨环境复制核对所选依赖，导入、导出完整环境核对全部素材。同一文件重开会重新核对。发出去的编号不会换成别的内容。
- 保存时先把变过的文本和新的 `environment.json` 写进 `.save`，再逐个换到正式位置。中途断电，下次打开会接着换完，或保留原来的一版。
- 文件夹里的其他文件不归环境管，保存时不会碰它们。

环境的 `id` 是它的标识，文件夹名只是名字。导出和导入保留标识。同一个大文件夹里已经有相同标识时，后打开或后导入的那份得到新标识。`env.save` 另存的总是新环境。`env.status` 的 `id` 可以读到它。

### 定位校验错误

打开失败时，先看报错指向的文件。能定位到合成时会给出环境内的相对路径，如 `Compositions/8.cut`。解析不了整份文本时，先修正文档语法。已读出逻辑的字段错误，按 `values` 下的路径定位。已有对象键的行用 `@键`，普通数组用从零开始的下标。

例如 `Compositions/8.cut /clips/@intro/layer · 来源 #3 · 成员 eyes` 表示第 8 号合成的 `intro` 行选用了第 3 号合成投影里的 `eyes`。遇到 `DanglingMember`，检查该行的来源和所选键。即使改动的是上游文件，报告的也是仍在引用失效成员的那一处。打开失败不改写原文件。在线提交遇到同一错误时，按合成编号和字段路径修正草稿，再提交整笔修改。

观察请求里的字段另行定位。例如 `#8 request /t` 配合 `UnknownRequestField`，表示本次请求传入了该投影未声明的 `t`。请核对投影格式的 `request` 声明，修改请求即可。MCP 调用方按 `err` 判断错误类型，`message` 供人阅读，措辞与候选项数量可能变化。

### 连同插件一起交接

`includePackages` 默认为 `false`，接收方要自己装好同样的版本。传 `true` 时，导出的是一个小一点的大文件夹：

```
root.json
Environments/夜航/…
Packages/ct.edit/1-199f8643/…
```

`Packages` 携带合成实际选用的包及它们依赖的准确版本。逻辑里通过 [resource](Resources.md) 选中的声库或模型也会连同包内全部附件一起复制，哪怕只选中了包内一个对象。仅出现在候选列表、可选 `data` 清单或一次性动作参数里的包不会因此加入作品。仅用于查看的独立编辑器、编译缓存、视图、手势、撤销记录和后台任务也不进入交接目录。

向他人交付前，先检查声库和模型能否再分发。若接收方应自行取得资源，保持 `includePackages=false`，并核对环境中的素材原件也可分享。即使不带插件包，导入成环境素材的原始文件仍会随环境交付。

`env.import` 两种目录都认，缺少的版本会装进接收端的 `Packages`，已有的其他版本不受影响。导入失败时撤回这次装上的版本。

导入核对对照表、素材摘要、分组、合成引用与包依赖。插件完全没装报 `MissingPackage`，装了但没有这一版报 `PackageDigestMismatch`，信息里是包名和摘要开头。补装后重试即可。CTI 必须符合接收端的目标平台和公开接口。导入成功后，源目录和新环境可以各自独立使用。

## 插件的版本

同一个插件可以同时装好几版，每个环境只用自己记下的那一版。

```python
c.call("install", path=str(Path.home() / "demo.dial.cti"))
for row in c.call("library")["packages"]:
    print(row["name"], row["release"], row["digest"][:8], row["newest"], row["environments"])
```

- 新装的单个 `.cti` 排到最新。新环境，以及没用过这个插件的打开中的空间，会用最新的一版。用着旧版的空间和环境照旧。
- `plugins` 传 `space` 时列出该空间实际使用的版本，省略时列出各插件最新的一版。`discover` 相同。
- `uninstall` 传 `digest` 只卸这一版，省略时卸下全部版本。打开的空间还在用时会拒绝。关着的环境还在用时报 `PackageInEnvironments` 并列出名字，传 `force=True` 继续。环境不会被改动，装回同一版后照常打开。
- 读不出来的包列在 `library` 的 `broken` 里，其他插件不受影响。重装这一版就能修好。

## 复制合成与上游内容

下面假设原环境已创建编号为 6、9 的合成。调用时两个空间都需打开。参数 `from` 是 Python 关键字，因此示例通过参数字典传入。

```python
source = c.call("state", space=space)
destination = c.call("state", space=copy_space)
result = c.call("env.copy", **{
    "space": copy_space,
    "from": space,
    "roots": [6, 9],
    "revision": destination["revision"],
    "sourceRevision": source["revision"],
})
print(result["ids"], result["map"], result["revision"])
```

`roots` 至少包含一份合成。宿主按逻辑 schema 中声明的 `ref` 逐层找出上游合成，同时按 `asset` 找出素材。两个镜头共用同一份录音时，目标只新增一份录音，两处引用都改指它。普通数字、局部对象的 `$id`、`local` 和 `member` 键保持原值。源环境的文件夹不会扩大复制范围，目标保留自己的分组。复制完成后可以关闭源空间。

`ids` 是按输入顺序排列的新根编号。`map` 给出所有被复制合成和素材的新编号，键是旧编号的十进制字符串，例如 `result["map"]["6"]`。新旧编号可能恰好相同，各自在自己的环境中解释。`revision` 是此次提交后的目标修订。任一指定的修订已变化时返回 `StaleRevision`，应重新读取两边状态再决定要复制的对象。复制失败时目标保留原内容。两边用着同一个插件的不同版本时返回 `PackageVersionDiffers`，目标还没用过这个插件时则跟随来源的版本。

## 文件夹只保存引用

`state.folders` 为名称到编号数组的映射。合成和素材共用同一套编号，可以放进同一组。组内顺序按传入顺序保存，一个对象可出现在多个组中，同组不能重复。

```python
reply = c.call("folder.set", space=copy_space, name="剪辑用",
               ids=result["ids"], revision=result["revision"])
c.call("folder.set", space=copy_space, name="剪辑用", ids=[], revision=reply["revision"])
```

传入完整的 `ids` 创建或替换分组。传空数组只移除该组，作品内容仍在。重复提交相同分组不会增加修订号。删除合成或素材时，各组对该编号的引用一并清理，变空的分组随之移除。撤销这次删除同时恢复原分组。合成逻辑中仍引用该对象时，整笔删除会被拒绝。
