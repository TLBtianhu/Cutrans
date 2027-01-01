# 0.46 · 可选资源和可复现的引用

安装一个合成插件时可以不装任何声库。插件依赖定义声库格式的包。每份声库也声明自己提供该格式的对象，宿主就能把它列为候选。选择其中一项才会改变作品。

## 独立开发一个资源包

先用名为 `lab.timbre` 的包声明 `"formats":{"lab.voice":{}}`。也可以使用已有格式。下例给出两个可选对象，清单写在 `voices/plugin.json`。只有文件时不需要 C 或 Zig 源码。

```json
{
  "abi":46, "name":"lab.voices", "title":"两个声音",
  "requires":["lab.timbre"],
  "exports":{
    "reed":{"format":"lab.voice","title":"簧片","path":"reed.bin"},
    "air":{"format":"lab.voice","title":"气流","path":"air","description":"一组采样",
           "avatar":"air.png","preview":"sample.wav"}
  }
}
```

把附件放进 `payload/`，包括 `reed.bin`、非空目录 `air/`、`air.png` 和 `sample.wav`。运行以下命令，输出目录须尚不存在。将整个输出文件夹装入宿主，只有清单无法提供附件。

```sh
python3 -B pack.py voices install-voices --files payload --lib timbre
```

`exports` 的对象键在同一包内唯一，为 1 至 64 个英文字母、数字、下划线或短横线。对象需要 `format`、`title`、`path`。标题可重名，另外可填 `description`、`avatar`、`preview`。路径相对包内的 `files/`，用正斜杠，不允许绝对路径、空段、点段、反斜杠或链接。`path` 可指向文件或非空子目录。头像和试听各指向一份附件。

## 消费方

合成插件直接依赖定义格式的 `lab.timbre`，不在 `requires` 或 `data` 里逐个列出声库。逻辑或动作的 Schema 采用下面的字段。

```json
{"voice":{"type":"resource","format":"lab.voice","title":"声音"}}
```

选择值写作 `"lab.voices/reed"`，空字符串代表未选择。允许不选时应提供可编辑的空状态。必须选择才可提交时加 `"required":true`。环境记录作品选中的包及其递归依赖的准确摘要。改选和撤销都沿用普通作品提交机制。[连同插件一起交接](Environments.md#连同插件一起交接)会带走已选包的所有附件。

仅在动作参数中选择模型，生成并采纳一份 WAV 时，该模型不因这次动作成为播放依赖。作品若须继续记录相同模型，在逻辑中保留相应引用。用户独有的录音用 `asset` 引用，其他合成产生的音色按相应格式用 `ref` 引用。

```c
const char *voice = c->text(c->get(values, "voice"));
if (voice && voice[0]) {
    const char *input = c->file(c, voice, "");
    if (!input) return c->fail(c, "无法使用选中的声音");
    // input 是本次调用中可读的文件或目录路径。
}
```

资源参数必须来自目标合成的逻辑或本动作已校验的参数。若导出的是目录，第三个参数可填目录下的相对路径。路径不会写进 CUT，不可跨回调保留。算法、权重与配套采样的组合是否合法由格式与使用方约定。附带静态文件和可选运行组件仍见[接口说明](Spec.md#附带文件和数据包)。

## 查询、显示和选择

声明一个 `resource` 字段就能在通用属性表中得到选择器。自定义布局可以放 `{"kind":"field","path":"/voice","control":"menu"}`。同一个字段在 MCP 中通过 [candidates](Objects.md#查询表单候选) 查询。下例把已有合成的声音切换到簧片。查询和查看菜单不会修改作品。

```python
r = c.call("candidates", space=s, id=target, path="/voice")
assert r["kind"] == "resource"
reed = next((row for row in r["items"] if row["value"] == "lab.voices/reed"), None)
if reed is not None:
    c.call("patch", space=s, id=target, revision=r["revision"],
           patches=[dict(op="replace", path="/voice", value=reed["value"])])
```

候选按字段声明的 `format` 筛选。每项的 `value` 是可直接提交的稳定标识，`label` 是显示标题。同名选项在标题后附上标识。资源项还返回 `format` 与已声明的 `description`、`avatar`、`preview`。两个附件名都相对于提供包的 `files/`，不传模型或采样内容。可选字段首项为 `{"value":"","label":"无"}`。没有匹配包时，可选字段只剩这一项，必选字段返回空列表。动作参数也可以查询，传入 `action` 与相对参数表的 `path`。候选仅表示当前可选范围，最终组合还须通过提交校验。

桌面自动化按稳定标识选择。例如设置 `/voice` 时，在脚本中点开 `id:field/voice` 后选择 `id:option/voice/lab.voices%2Freed`。标识中的斜杠只在控件目标中写作 `%2F`，写入 CUT 和 MCP 时用原值。


## 附件寿命

运行中的快照记住包内容的摘要。只在第一次打开附件时确认该摘要仍可用，并持有它直到求值完成，包括等待、join 和原生资源的释放。仅仅出现在候选列表不会阻止卸载。首次读取前包已被移除或被另一版替换时，请根据最新输入重新发起操作。后台动作采纳时仍复核实际读取的附件。作品中明确选择的资源有独立的持久依赖。

file 返回的路径只在调用内借用。解码器、工作线程或跨帧状态若要继续访问，必须自己打开并持有文件、映射或数据。不得在另一个回调沿用借来的字符串。
