# 编辑器、投影与手势

一份合成可以有多个编辑器。比如在时间线上拖动字幕起点，会改变合成逻辑，下游会看到字幕提前或推迟。把时间尺放大两倍，只改变当前视图。另一位作者可以同时在同一合成上编辑字幕文本。

| 要表达的东西 | 存放位置 | 谁能读到 |
|---|---|---|
| 作品内容 | 目标合成 `schema` 定义的 `values` | 当前合成及其编辑器。其他合成经 `read` 读投影 |
| 向下游交付的唯一结果 | `projection` 指定的格式，`ct_render` 生成 | 引用方、播放器、目标的编辑器按需取用 |
| 工具、选中项等编辑器私有设置 | `editors.<键>.schema` | 按空间、观察者、视图、合成和编辑器区分 |
| 公共取景等可复用状态 | 提供包的 `viewTypes` 定义类型，编辑器的 `bindings` 指定实例 | 挂接同一具名视图、同一层目标、同一实例的组件 |
| 这次按下抓住的对象和起点 | `ct_interact` 返回的 `gesture` | 同一笔的后续事件，结束后销毁 |

## 在两个组件里使用同一份取景

地图和标尺需要一起平移。先在公共包 `map.axes` 里声明状态类型。这个包可以只提供类型。

```json
{
  "abi": 49, "name": "map.axes", "title": "地图坐标",
  "viewTypes": {
    "range": {"type":"object", "fields":{
      "origin":{"type":"number","default":0},
      "span":{"type":"number","min":0.01,"default":10}
    }}
  }
}
```

在使用方的 `requires` 中加入 `map.axes`。下面是一个编辑器声明中的两个并列字段。

```json
{
  "schema": {"type":"object","fields":{"guides":{"type":"boolean","default":true}}},
  "bindings": {"window":{"type":"map.axes/range","instance":"main"}}
}
```

这时 `ct_draw`、`ct_interact` 和 `view` 命令读到的设置形如 `{"guides":true,"window":{"origin":0,"span":10}}`。标尺可以把同一个实例绑定到自己的 `extent` 字段。将概览图绑定到 `overview` 则得到相同类型的独立范围。字段名由编辑器选择，不能与私有字段重名。一个实例在一个编辑器内只需绑定一次。

1. 先用 [view.create 或 view.attach](Views.md) 挂接具名视图，指定要编辑的合成。同一个视图的连接共用实例。只在单个编辑器临时试画时，可以沿用连接私有的临时状态。
2. 用 `view` 取得当前设置。未赋值的实例从提供包的 Schema 初始化。把 `window.origin` 改成 5，连同其他设置交回 `view` 的 `settings`，或在手势回复中交回 `view`。绑定的值按提供者的 Schema 校验。省略某个绑定字段会保留它当前的值。只改一份实例时也可以直接使用 `view.update`，携带上次读到的 `generation`。
3. 换到标尺，读取 `extent.origin` 应得到 5，概览图的位置仍为 0。手势预览只改草稿，松手成功才发布。修改公共取景后要重新观察，再用新画面拾取。旧取景中的手柄可能已经移出画面。

编辑器的绑定只在该视图当前挂载的目标上生效。进入来源时由[定位](Location.md)给出位置，子层可以采用自己的取景。原位返回恢复上层的状态。主题、作品的逻辑和投影不参与这次状态传递。

## 谁来画标尺

`editors.<键>.presentation` 是交给 [GUI](Workspace.md#共用主视图状态) 的可选对象。桌面按当前监看编辑器的设置展开声明，把结果作为 `monitor.editorPresentation` 传给 GUI。

- `monitor` 声明能否按当前视图[只取声音](Monitoring.md)。它是固定的布尔值，省略为 `false`，只有 `as:"audio"` 或 `as:"av"` 可以启用。
- `transport` 提示 GUI 是否提供播放条，取布尔值。
- `ruler` 提示谁画时间尺。显示时间尺、显示播放条和提供监听互相独立，布局提示不改变求值和依赖。

例如下列波形跟随主取景，自己只画波形和网格，向出厂 GUI 借用外部时间尺。

```json
{
  "bindings": {"detail":{"type":"ct.timeline/range","instance":"timeline"}},
  "presentation": {"ruler":"external"}
}
```

如果同一编辑器开始直接画刻度和数字，只需把 `ruler` 改成 `"self"`，取景仍然共用。只要播放条、不要标尺时写 `"presentation":{"transport":true,"ruler":"none"}`。频谱图只画频率轴，也无需播放时写 `"presentation":{"transport":false,"ruler":"none"}`。出厂 GUI 的省略规则见[工作区](Workspace.md)。其他 GUI 可以自行解释提示。切换编辑器时用同一个具名视图检查外部标尺的数量和取景，单看 `bindings` 无法判断一张图里有没有刻度。

同一个编辑器也能随工具切换。例如打开字幕校对时间轴时由编辑器画尺，关掉后改用外尺。

```json
{
  "schema":{"type":"object","fields":{"timeline":{"type":"boolean","default":true}}},
  "presentation":{"ruler":{"field":"timeline","cases":{"true":"self","false":"external"}}}
}
```

除 `monitor` 外，`presentation` 的直接成员可以是常量，也可以用上述 `field` 和 `cases` 选出一个常量。带其中任一键的对象保留给这种写法，必须恰好同时提供这两项。字段须为本编辑器私有 `schema.fields` 中的顶层布尔值或带 `enum` 的字符串。`cases` 的键须恰好覆盖 `true`、`false` 或全部枚举存储值。分支值直接交给 GUI，不递归展开。`transport` 的每个分支都必须是布尔值。未知字段、类型不符、缺少或多出分支都会在检查清单时报错。

首次显示采用字段的有效默认值。之后按当前观察者、视图、层、目标和完整编辑器标识取已提交的设置。改动这项开关后，GUI 收到的分别是 `{"ruler":"self"}` 或 `{"ruler":"external"}`，无需读整份视图或作品。预览、取消和另一份视图的工具变化都不改变这里的布局。恢复 [VIEW](ViewFiles.md) 时从设置重新得出同一结果。

## 交付绘图区与拾取

谁画标尺由上面的声明决定。标尺实际应画在哪里，要看**这一张编辑图**。例如绘制 960 × 480 的波形，左侧 96 像素写声部名，右边留 16 像素。图内 `x=96` 对应 −0.125 秒，`x=944` 对应 9 秒。让 `ct_draw` 在 `output` 旁交付以下 `plot`，同一矩形和起止值也用于画波形和在 `ct_interact` 中拾取。外尺由 GUI 按[实际呈现几何](Geometry.md)与画布对齐。

```json
{"plot":{"x":96,"y":0,"w":848,"h":480,"mapping":"linear","a":-0.125,"b":9}}
```

对数频率轴可用 `mapping:"log"`。无法用单根轴表达的画面，例如三维场景、折返曲线或极坐标图，用 `mapping:"pick"`，省略 `a,b`。编辑器在 `ct_draw` 中按实际可见部分发布可操作的[图内目标](Automation.md#编辑器提供的图内目标)。同一点可能有多个候选。在 `ct_interact` 中按观察时的相机、视角、图像尺寸和内容执行射线相交或自己的命中算法。按下时把被选中的稳定键和拖动依据写入 `gesture`，避免拖过另一物体时改选。只有编辑器掌握遮挡关系，不能把候选顺序当作深度。见[按帧复核](Frames.md#读取这一帧的绘图区)。

## 给已有合成增加编辑器

[刻度盘](../example/demo.dial/plugin.json) 自带编辑器 `demo.dial/main`。下面另写一个包，用拖动控制刻度盘的 `amount`。两者编辑同一份逻辑。安装这个包无需改动刻度盘或已有作品。移除这个包后原合成仍能计算。

`plugin.json`

```json
{
  "abi": 49,
  "name": "desk.dial",
  "title": "刻度工具",
  "requires": ["demo.dial"],
  "editors": {
    "strip": {
      "target": "demo.dial",
      "title": "水平刻度条",
      "as": "image",
      "pointer": true,
      "schema": {
        "type": "object",
        "fields": {"guides": {"type": "boolean", "default": true, "title": "显示中线"}}
      }
    }
  }
}
```

`target` 填**合成包名**。把编辑器放在目标包里时写本包名。另做一个包时必须把目标直接列入 `requires`。一个包可以提供多项编辑器，每项的键使用与包名相同的字符规则。完整标识由**提供编辑器的包名**和键组成，这里是 `desk.dial/strip`。同包共用一对入口，可按 `c->editor` 分派，例如 `!strcmp(c->editor,"desk.dial/strip")`。这个字符串只在绘制和交互入口提供。

`plugin.c`

```c
#include "Cutrans.h"

CTV ct_draw(CT *c, CTV values, CTV view) {
    size_t w=(size_t)c->number(c->get(c->request,"width"));
    size_t h=(size_t)c->number(c->get(c->request,"height"));
    double edge=w*c->number(c->get(values,"amount"));
    int guides=c->number(c->get(view,"guides"))!=0;
    void *bytes;
    CTV image=c->buffer(c,w*h*4,&bytes);
    if (!image) return NULL;
    uint8_t *p=bytes;
    for (size_t i=0;i<w*h;i++) {
        size_t x=i%w;
        uint8_t value=x<edge ? 190 : 45;
        *p++=(guides && x==w/2) ? 255 : 30;
        *p++=value;
        *p++=value;
        *p++=255;
    }
    return image;
}

CTV ct_interact(CT *c, CTV values, CTV view, CTV event, CTV gesture) {
    CTV reply=c->object(c), action=c->object(c), args=c->object(c);
    if (!reply || !action || !args) return NULL;
    if (!strcmp(c->text(c->get(event,"phase")),"down")) {
        gesture=c->object(c);
        if (!gesture) return NULL;
        c->put(c,gesture,"span",c->get(event,"width"));
        c->put(c,reply,"gesture",gesture);
    }
    double span=c->number(c->get(gesture,"span"));
    if (span<=0) return c->fail(c,"缺少按下时的画幅");
    c->put(c,args,"value",c->num(c,c->number(c->get(event,"x"))/span));
    c->put(c,action,"name",c->str(c,"set"));
    c->put(c,action,"args",args);
    c->put(c,reply,"action",action);
    return reply;
}
```

例如按下时图宽 200 像素，拖到横坐标 80，回复中的 `action` 就是 `{"name":"set","args":{"value":0.4}}`。宿主调用 **demo.dial** 声明的同步动作，`ct_action` 把位置改为 0.4。也可像[自带编辑器](../example/demo.dial/plugin.zig)那样直接返回完整新 `values`。两种方式都由目标合成的事务校验和提交。

## 两个入口的约定

- 宿主分别记录绘制和交互实际读取的逻辑。按下时先复核所见画面。拖动和松手时核对这次手势读过的字段。若用了轨道的稳定身份，读 `c->byKey(rows,key)` 后取增益，其他轨道换序不会改变这笔编辑。按位置取行时，目标位置换人就需要重新观察。
- 自绘可从[画布组件](Canvas.md)开始。在 `ct_draw` 中通过 `c->appearance(c)` 读取浅色或深色外观，其他入口得到 NULL。用[同一个几何定义](Appearance.md)绘制和拾取，不依赖当前颜色判断手势。
- `ct_draw` 接收目标逻辑和当前视图。`as` 可取 `image`、`audio` 或 `av`，正常观察返回[对应终端](Spec.md)的值，监听的单独音频请求见[示例](#只让当前视图静音)。只画时间线时无需计算成片。要叠加成片，可在此入口调用 `CTV p=c->preview(c)` 并检查 NULL，按当前请求取得目标投影。编辑图只用于显示。通用播放器用 `ct_play`，只接收投影和请求。
- 纯声音结果没有画面手势。要让 GUI 和 MCP 找到图中的对象，可以用 `{output,targets?,plot?}` 同时交付画面与[图内目标](Automation.md#编辑器提供的图内目标)、[绘图区](#交付绘图区与拾取)中的一项或两项。目标带稳定键、动作和原图像素矩形，按需附上显示名称、数值与单位。手势仍由 `ct_interact` 解释。
- `pointer:true` 时需实现 `ct_interact`。只显示编辑画面可省略两者。不需要设置时，视图 Schema 写 `{"type":"object","fields":{}}`。只用通用属性表可省略整个 `editors`。
- 输入只读。两个入口的 `c->state` 均为 NULL。可按目标合成的声明读其引用和素材。使用库函数时由编辑器包声明依赖。视图 Schema 须能从默认值初始化，不得声明 `ref` 和 `asset`。用 `local` 或 `member` 保存可清空的选择，见[对象和事务](Objects.md)与[投影目录](Projection.md)。
- 编辑器在舞台上打开时，`schema` 声明的视图参数会自动排成画面上方的一条工具条。用 `tools` 指定优先展示的字段和顺序，例如 `"tools":["tool","color","size"]`，其余收进「更多」。控件间有依赖时，先排上级选择。例如要选轨道后才能选片段，窄窗口会优先保留轨道选择。依赖由 [Schema 的引用路径](Objects.md)推导。写空数组表示画面里已有自己的工具，不需要工具条。没有写时按类型和依赖排列。字段名写错会报 `UnknownTool`。
- 分层、分轨和数据这类没有直接画面的结果，如果有可以操作的编辑器且没有对应的声音播放器，舞台会直接打开编辑器。
- 桌面会在请求里带上 `scale`，也就是每个界面点对应几个图像像素，取 0.5 至 8。用 `ct_scale(c)` 读取，没有提供时返回 1。文字和手柄按点来定大小，例如 11 点的字高取 `11*ct_scale(c)`，窄面板和高分屏上都看得清。绘制和命中要用同一个倍率。`c->preview(c)` 和上游读取不会收到它，投影不能随屏幕变化。
- `ct_draw` 从 `c->request.position` 读具名视图的当前位置。Zig 写法为 `c.get(c.request(), "position")`。这个对象由宿主在本次观察时填入，单独监听声音、未挂接或未定位时为空，调用者不能在 `observe.request` 中填写。手势期间 `ct_interact` 看到的是按下所用画面的位置。比如进入来源获得 `{"station":"A3"}` 后，编辑器可以高亮这个车站。位置不会传给 `preview` 或目标的运算。
- `event` 含 `phase`、`x`、`y`、`width`、`height`、`pressure`。左上角为原点，坐标以观察图像素计，允许小数，位于 [0,width) 和 [0,height)。`pressure` 取 0 至 1。手势沿用按下时的观察参数。比如时间画布传入的 `t` 仍可读取，静态画布无需提供。完整取样条件在 `c->request`。
- 回复对象只能含 `values`、`action`、`view`、`gesture`、`position`。`values` 与 `action` 互斥，也可都省略。前者为目标的完整逻辑，后者为目标声明的同步动作名和参数。`view` 和 `gesture` 各自按需返回完整对象。省略则沿用先前状态。手势初值为空对象，需要修改时先 clone，只可存 JSON 值。用 `store` 暂存的素材在成功提交时才采纳。
- 若这笔操作要改变具名视图的位置，在 `up` 回复中给出完整的 `position` 对象，例如 `{"position":{"t":36.5}}`。它会和焦点、共享实例、作品改动一起通过提交检查。若当前位置已离开按下所用画面的位置，且仍与这笔操作的目的地不同，整笔提交返回 `StaleView`。重新观察后再操作即可。未写入 `position` 的手势可继续编辑。在未挂接的临时视图中无法写入具名视图的位置。
- 一笔从 `down` 开始，经过零次或多次 `drag`，最后的 `up` 也带坐标。单击新增对象只在按下时新增一次。按下命中对象后把稳定键与起点放入 `gesture`，后续事件沿用原目标。拖动只改私有草稿，抬起时逻辑最多提交一次。只改视图或逻辑不变都不产生修订。取消、断开、冲突或关闭时丢弃未提交内容，插件不收到 `cancel`。

## 局部画布和独立试跑

时间轴编辑器可用[公共时域映射](Timeline.md)把时间换成画布上的位置，拾取时按同一映射反查时间。缩放与可见区间归当前视图。进入另一合成时，采样时间由[引用者](Location.md)定义。

在 `ui` 中加入 `canvas` 节点，把 `editor` 设为完整标识。显示范围由布局分配，绘制和命中测试使用实际请求中的像素尺寸，见[界面约定](Interface.md)。从画内开始的拖动若在画外松开，使用最后一次有效画内坐标和笔压。按 Esc、失去焦点或断开连接则丢弃手势。

[独立模拟器](Mock.md) 可用 `--draw` 试绘、用 `--interact` 回放一笔手势。独立编辑器可用 `--lib` 提供目标包，或使用公开逻辑声明和固定的 `--input` 投影。没有目标清单时，用 `--values` 传入完整逻辑。模拟器只记录编辑器请求的动作。要核对动作逻辑，可把记录中的参数传到目标包的 `--action` 和 `--args`。

## 进入来源时的初始选中

编辑器可用 `"focus":"track"` 指定一个顶层视图字段。它必须是 local，target 指向目标合成的顶层稳定数组，例如 `"track":{"type":"local","target":"/tracks"}`。这让通用检查器和自绘编辑器能在打开同一来源时选中同一对象。`focus` 写在编辑器声明里，与 schema 同级。不要将它放在作品逻辑里。

引用者只给出投影的公开成员，例如 `{"collection":"tracks","key":"solo"}`。进入来源后，宿主依照来源 publish 中 tracks 的映射确定 selectionPath，例如 /tracks/@solo。其他集合中同名的键没有影响。当前编辑器明确声明了该焦点且数组路径匹配时，初始视图的 track 才会收到 solo。切换对象时清空依赖原行的下级选择，缩放和工具按原样保留。没有对应声明时不猜测字段名。详见[定位与返回](Location.md)。

## 同一视图里的选择

定位结果里的 `/tracks/@solo` 代表整行。写入[具名视图](Views.md)时传 `"focus":{"path":"/tracks","keys":["solo"]}`。在编辑器自己的设置里只写 `track="solo"`。插件只声明一次 focus，宿主负责在三种写法间转换。画布缩放、播放位置、主题和包名都不能代替行键。

用 `view` 选中编辑器，未传设置时跟随该数组已有的单选。用 `view.update` 传同一路径和一个有效键时，已选编辑器随之切换。键已消失会收到 `PathNotFound`。传空列表可清空主选择。多选保留整组键，单值字段不会挑其中一行。未声明 focus 或只执行过 observe 的编辑器不会被自动选中。

画布内只需在交互返回的 view 里改主选择。按下或拖动时变化仅属于草稿。成功松手后才把改变的键发给同一具名视图。其他连接仍需重新观察再操作。手势期间同路径反选可能收到 `GestureInProgress` 或 `ViewBusy`，改时间不需要等这笔完成。试验时应加一个同名键的其他数组并验证不会误改。

## 只让当前视图静音

这个小合成在第 0 帧输出一个单声道测试脉冲。编辑器默认亮绿灯并播放原声。勾选「本视图静音」后，指示灯变灰，这个视图的试听归零。其他视图和下游合成仍能取到脉冲。将以下两段分别存为 `demo.pulse/plugin.json` 和 `demo.pulse/plugin.zig`。

```json
{
  "abi":49, "name":"demo.pulse", "title":"测试脉冲",
  "formats":{"demo.pcm":{"present":"audio","request":{"type":"object","fields":{
    "t":{"type":"number","default":0},
    "rate":{"type":"integer","min":1,"default":48000},
    "frames":{"type":"integer","min":1,"default":2048}
  }}}},
  "projection":"demo.pcm", "schema":{"type":"object","fields":{}},
  "editors":{"lamp":{
    "target":"demo.pulse","title":"监听灯","as":"av",
    "presentation":{"monitor":true,"transport":true,"ruler":"none"},
    "schema":{"type":"object","fields":{
      "mute":{"type":"boolean","title":"本视图静音","default":false}
    }}
  }}
}
```

```zig
const ct = @import("cutrans");
const V = ct.Value;

fn pulse(c: ct.Call, muted: bool) V {
    const w = ct.audio.window(c, c.request()) orelse return null;
    const pcm = c.buffer(ct.audio.size(w.frames, 1)) orelse return null;
    @memset(pcm.bytes, 0);
    if (!muted and w.first <= 0 and -w.first < w.frames) {
        const offset: usize = @intCast(-w.first * 4);
        pcm.bytes[offset..][0..4].* = @bitCast(@as(f32, 0.125));
    }
    return ct.audio.value(c, pcm.value, 1, 0);
}

export fn ct_render(raw: *ct.CT, _: V) V {
    const c = ct.Call{ .raw = raw };
    return pulse(c, false);
}

export fn ct_draw(raw: *ct.CT, _: V, view: V) V {
    const c = ct.Call{ .raw = raw };
    const muted = c.number(view, "mute") != 0;
    const audio = if (muted) pulse(c, true) else c.preview();
    if (audio == null or c.matches(c.request(), "signal", "audio")) return audio;

    const n: usize = @intFromFloat(c.number(c.request(), "width") * c.number(c.request(), "height"));
    const image = c.buffer(n * 4) orelse return null;
    const color: [4]u8 = if (muted) .{ 90, 90, 90, 255 } else .{ 21, 174, 112, 255 };
    for (0..n) |i| image.bytes[i * 4 ..][0..4].* = color;
    const out = c.object() orelse return null;
    c.put(out, "audio", audio);
    c.put(out, "image", image.value);
    return out;
}
```

在 SDK 根目录运行以下命令。前两次的 `result.audio.pcm` 和 `result.pcm` 应有相同的字节数与摘要。第三次只改视图，`result.pcm` 是 32 字节的全零缓冲。去掉 `--draw` 和 `--view`，只请求 `{"frames":8}` 可检查原投影。

```sh
python3 -B mock.py ../demo.pulse --draw --request '{"frames":8,"width":2,"height":1}'
python3 -B mock.py ../demo.pulse --draw --request '{"frames":8,"signal":"audio"}'
python3 -B mock.py ../demo.pulse --draw --request '{"frames":8,"signal":"audio"}' --view '{"mute":true}'
```

只取声音时，`ct_draw` 直接返回 `{pcm,channels,latency}`，不用分配图像，也不交付目标和绘图区。连续播放每块都可独立请求。注意按 `t` 计算当前块的起点，避免把测试脉冲重复放到每一块的开头。真机接入见[按视图试听](Runtime.md#按视图试听)。
