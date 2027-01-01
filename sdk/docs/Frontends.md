# 0.49 · 服务、编辑入口与呈现

在只安装应用的机器上，首页能管理环境和本地包，基础命令 `run --isolated` 可读写并执行事务。先通过它安装需要的服务。编辑空间可以暂时没有窗口或 MCP。手动安装的呈现包不写入合成或环境依赖。全局已安装并启用的提供者按下述规则选择，环境内的同名包不替换当前用户的入口。

## 从空配置准备一套测试入口

从独立的服务目录安装，示例中的 platform 是桌面应用或无窗口程序的可执行文件绝对路径，profile 是自己的临时配置目录，folder 指向含有 index.json 的独立服务目录。先安装，再连接。

```python
from client import Client, install_services

installed = install_services(platform, profile, folder, services=["gui", "mcp", "encode.png", "encode.wav"])
with Client(platform, home=profile, mode="isolated") as c:
    print(installed, c.call("service.list")["services"])
```

只需命令入口时传 `services="mcp"`。不给 services 会安装索引中所有服务提供者及其依赖，空列表不安装。安装前核对声明、摘要及依赖顺序，安装后验证实际可发现的服务。每个包分别提交。遇到错误时前面成功安装的包仍然存在。Client 连接不会自动安装、下载或修改服务。

## 最小服务

plugin.json
```json
{"abi":49,"name":"example.echo","title":"回声","services":["echo"]}
```

plugin.zig
```zig
const ct = @import("cutrans");

export fn ct_service(raw: *ct.CT, input: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const result = c.object() orelse return null;
    c.put(result, "received", input);
    return result;
}
```

按[入门](../README.md)打包。services 为非空、不重复的技术名称列表。一个包可以同时提供多个服务，使用 `c.text(c.get(c.request(), "service"))` 区分。服务是同步函数，参数仅在本次调用内有效。用 `c.fail` 报错。需要函数库时声明 requires 和 link。服务不自动获得访问其他作品的能力。

```sh
printf '%s\n' '{"op":"install","args":{"path":"/absolute/example.echo.cti"}}' '{"op":"service.list","args":{"service":"echo"}}' '{"op":"service.call","args":{"service":"echo","name":"example.echo","input":{"x":1}}}' | "$CUTRANS" run --isolated
```

`service.list` 返回可用的 services 数组和全部提供者的 providers 数组。`service.call` 必填 service 和 input，返回对象的 value 字段是结果。外部输入输出采用 JSON，本地媒体专用接口见 [Codecs.md](Codecs.md)。可指定 name。未指定时先看 [CUTRANS_PROVIDERS](Availability.md) 中对应的选择，例如 `{"gui":"ct.gui","encode.png":"ct.png"}`。否则按包技术名排序取第一个可用实现。明确选了不存在或不提供该能力的包时报告错误。安装不自动启用其他依赖。

## 编辑空间的根界面

提供 gui 服务。输入为窗口点 width、height、布尔 dark、当前合成号 id（空为 0）、当前局部状态 route 和 event（初始均为空串）。`monitor` 是当前监看来源的声明摘要，未选中合成时为空对象。有来源时包含 `format`、`present`、`request`（投影格式的请求 Schema）、`editor` 和 `player`（未选择时为空字符串）、`bindings`（该编辑器的状态引用声明，缺省为空对象）、`editorPresentation`（当前编辑器的呈现提示）和 `presentation`（目标合成包的呈现提示）。两份提示缺省均为空对象。布局插件可据此选择组件。切换监看来源或更改影响呈现提示的已提交编辑器设置会重新求布局。移动游标或只改与布局无关的状态无需重排。输出包含 root 组件树。没有预定义的页面，也无需标签。用 [Workspace.md](Workspace.md) 和 [Workspace.zig](../api/Workspace.zig) 组合控件，配置事件和一窗多视图。深浅、尺寸、当前合成、局部状态或服务提供者改变，窗口会重新求布局。只改作品字段时挂载的控件自行更新。

菜单入口、按钮、页面和组织规则属于所选 GUI。它可以用原始控件独立工作，也可以声明 uses 请求呈现服务。官方界面需要 schema 和 canvas 两种能力。见 [服务选择](Availability.md) 和 [安装预设](Repository.md)。在开发界面时优先使用公开组件和同进程借用的帧。另起窗口事件循环可用下文的 frontend。

## Schema 和 Canvas

schema 服务接收 {schema,ui,plugin,actions,editors,width,height,dark}。桌面在[测出面板](Interface.md#属性面板先测量再生成控件)后才请求布局，width 和 height 均为正数，单位为逻辑点。dark 表示当前显示使用深色主题。其中 ui、actions、editors 未声明时为 null。返回 {layout:节点} 或 {layout:null}，后者使用完整的自动表单。可返回不同的分组、行、滑杆、画布等组合。在输出中还可以指定自动表单如何选控件。bounded 取 slider、knob 或 number，作用于未指定样式且有上下界的数值。segments 是 0 至 8 的整数，选项数不超过它时用分段按钮，0 表示一律用菜单。窄处最多显示两项。显式布局和字段自己的样式优先。只有布局需要这个服务，基础字段约束与提交始终由运行时检查。

canvas 服务接收 {width,height,aspect}，输入为容器宽高和内容宽高比，均为正数。输出 {x,y,width,height}，使用相对于容器左上角的点，必须是完全位于容器内的正矩形。显示及对应命中共用该矩形。业务插件通过 [ct.Canvas](Canvas.md) 进行绘制，使用 [Gestures.md](Gestures.md) 的观察坐标。服务不修改实际投影像素。自定义 GUI 需要挂载哪些公共组件，就先安装相应的提供者。提供者可独立替换并卸载。只有直接使用特定包定义或代码时才在 requires 中指定其包名。

取景矩形同时决定纹理放置和命中。先把相对坐标加到容器原点，再分别把原点和宽高舍入到设备像素。裁剪只限制可见范围，不改变图像原点。例子中的高度 152 可以由 ct_service 通过 `c.num(152)` 返回。清单和服务都按数值检查整点高度，152.5 会被拒绝。

## MCP

mcp 服务收到 {packet,nullValue:null}。解析失败时 packet 为 null，另有 error 字符串。只选择以下一种返回形式。

- {reply:完整 JSON-RPC 响应} 用于握手、ping 和协议错误。需返回 JSON null 时可借用输入中的 nullValue。
- {silent:true} 不回包。
- {catalog:true} 返回公开命令目录。
- `{op:命令名,args:参数对象,media:结果路径列表}` 按统一操作表执行。省略 `media` 时只返回文本。

`media` 指明哪些结果对象可以交付独立的图片或声音块。每条路径用字符串数组表示，从命令结果的根对象逐级取字段。`[[]]` 指定根对象。比如 `transaction` 的[取样预演](Transactions.md#取样预演)使用 `[["sample","comparison","original"],["sample"]]`，按原内容、预演内容的顺序交付。未返回的路径会跳过。只提取这些位置直接包含的 `image` 和 `audio`，作品参数和普通 JSON 内的同名字段保持原样。

每个媒体块的 `_meta["cutrans.path"]` 记录所属对象路径。先读文本块的 JSON，再按路径把媒体块的 `data` 填回对应对象，字段名为块的 `type`。同一次回复可以有多张图片、多份声音。[Python 客户端](../client.py) 的 `call` 已自动还原，`request` 保留原始块。

附加连接使用目标运行时选择的 MCP 服务。通过 [Views.md](Views.md) 挂接视图。单独安装 ct.mcp 即可用 MCP 调用非图形操作。需要 PNG 或 WAV 交付时再安装相应编码器。窗口自己的悬停和输入法状态不经 MCP 传送。

## 自己开窗口或接另一套交互协议

需要完全自定窗口时，声明 `services:["frontend"]`。入口仍可用 Zig 实现。只连接命令行时无需图形库。它不依赖 gui 或 mcp。先在运行中的桌面或 `cutrans-headless serve` 安装包，再用相同 CUTRANS_HOME 启动 `cutrans frontend example.window 参数一 参数二`。未发现运行中的空间服务时退出，绝不另建副本。

每次启动使用独立进程。主线程调用一次 ct_service，input.args 是命令行参数的字符串数组，input.endpoint 是本次调用独有的连接。可在其中运行自己的事件循环。返回空对象表示结束，错误用 c.fail。关闭窗口只断开这个连接。普通 service.call 无法构造 endpoint，先检查是否收到它。这个入口不用内建桌面的标签或布局。

下面的 `plugin.zig` 通过 macOS 或 Linux 的 POSIX 套接字向运行时查询一次服务目录并退出。对应的清单是 `{"abi":49,"name":"example.window","title":"独立入口","services":["frontend"]}`。

```zig
const std = @import("std");
const ct = @import("cutrans");

export fn ct_service(raw: *ct.CT, input: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const stream = ct.Frontend.fromInput(c, input) orelse return c.fail("请用 frontend 启动");
    const allocator = std.heap.c_allocator;
    const line = stream.exchange(allocator,
        \\{"op":"service.list","args":{}}
    ) catch return c.fail("服务目录查询中断");
    defer allocator.free(line);
    // line 是与 run --attach 一致的 JSON 回复，业务错误也有回包。
    if (line.len == 0) return c.fail("收到空回复");
    return c.object();
}
```

[Frontend.zig](../api/Frontend.zig) 的 `exchange` 每次收发一行。入参和返回切片均不含换行。函数阻塞到回包，可交给专用工作线程。通信中断或接收失败后停止使用该连接。也可自行读写 `stream.fd` 双向流，每行一条紧凑 UTF-8 JSON，与 run --attach 同协议。不要混用两种收发方式。连接在退出时由运行器收回。只有连接可以交给通信线程，CT 和 CTV 仍限定在本次调用线程，返回前须收回全部线程。跨进程传图需要显式编码器。内置窗口组件就地展示帧，无此传输开销。

## 只读取当前合成

编辑器已从视图得知 space 和 id 时，可用三次局部读取。即使空间里还有很多合成，也无需下载完整 state。

```python
target = dict(space=space, id=number)
meta = c.call("read", **target, metadataOnly=True)
spec = c.call("discover", space=space, plugin=meta["plugin"])["plugins"][0]
field = c.call("read", **target, revision=meta["revision"], path="/amount")
```

meta 返回 title、plugin、revision、id。选择字段时先看 spec 的 schema。普通 read 返回 value、revision、id、path 和 stablePath。修改时用读回的 revision 和 stablePath。若打开时版本已变，重新读取目标。只有需要完整逻辑才省略 path。
