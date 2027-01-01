# 桌面自动化中的同名控件

在编辑空间里，「新建」打开选择面板，面板里只有能新建合成的插件，点一个就创建并打开。点侧栏里的合成打开已有作品。同名的合成很常见，脚本可以直接按对象标识选择。

```sh
cutrans --studio --environment "演示" --silent \
  --nanoui-snapshot="$PWD/选择.png" \
  --nanoui-script="id:composition/2;targets:$PWD/目标.json"
```

这个例子要求「演示」环境里已有编号 2 的合成，且该行在当前窗口可见。它会在离屏窗口内选中该行，并把已声明标识的可见控件写入 JSON。窗口关闭后，标准输出报告当前合成的 `id` 和环境的 `revision`。单纯选中不会改变修订。若要先查看有哪些目标，可以单独运行 `targets:$PWD/目标.json`。

| 脚本步骤 | 所在区域 | 控件角色 | 动作 |
| --- | --- | --- | --- |
| `id:composition/new` | `sidebar` | `button` | `openCreate` 打开新建面板，不产生修订 |
| `id:plugin/demo.dial` | `create` | `button` | `createComposition` 用刻度盘插件新建并打开一份合成，会产生修订。面板打开后才存在 |
| `id:composition/2` | `sidebar` | `row` | `openComposition` 打开当前环境里编号 2 的合成 |
| `id:menu/inspectors/desk.dial/strip` | `inspectors` | `option` | `choose` 选用已安装的指定编辑器 |
| `id:job/<任务键>/discard` | `tasks` | `button` | `discard` 丢弃该任务 |

插件和编辑器使用完整技术名称，合成使用当前环境里的数字编号。编号从 MCP 的 `create` 返回值或 `state` 中读取，重命名、筛选、窗口大小和列表次序都不会改变它。复制到新环境后要重新取得编号。任务键来自当前会话的 `job.start` 或 `job.list`，同一行的其他动作包括 `preview`、`commit`、`cancel`，具体取决于任务状态。

`--nanoui-script` 按分号顺次执行，每一步重新读取第一个窗口当前的控件树。新建一份刻度盘写作 `id:composition/new;id:plugin/demo.dial`。筛选后只能激活仍显示且可操作的控件。要切换单合成检查器的编辑器，先打开菜单，再选择菜单项，例如 `click:编辑器;id:menu/inspectors/desk.dial/strip`。编辑器键中的斜杠保留原样。

`click:刻度盘` 只在有一个匹配的控件时点击。它按完整标签查找，也能定位控件内显示的数值或波形刻度。同名时会报告 `AmbiguousTarget`，列出可用的 `id:`、区域、角色和动作，然后停止后续步骤。未找到标识会报告 `TargetNotFound`，被禁用或遮挡的目标分别报告 `TargetDisabled` 和 `TargetObstructed`。脚本失败不会撤销此前已经提交的编辑。

`targets:` 文件中的每一行记录 `id`、`scope`、`role`、`action`、`label`、`value`、`hint`、`selected`、`enabled`、`available` 和几何信息。`available` 表示该控件当前可激活。macOS 辅助功能的 `AXIdentifier` 使用相同标识。脚本的 `id:` 与辅助功能按下动作走相同的控件事件，指针拖动仍使用控件在当前窗口中的实际范围。

几何信息从窗口内容区左上角起算，横向向右、纵向向下。矩形写成 `{x,y,w,h}`，包含左、上边界。

| 字段 | 含义 |
| --- | --- |
| `rect` | 裁切后可见的逻辑矩形，单位为点 |
| `plot` | 可选的[实际绘图区](Geometry.md)，`x,y,w,h` 用窗口逻辑点。横轴 `mapping` 为 `linear` 或 `log` 时附带两端值 `a,b`，按点拾取时为 `pick` |
| `deviceScale` | 每个窗口逻辑点对应多少设备像素 |
| `pixels` | 完整内容在窗口中的设备像素矩形，滚动裁切不改变内容的原点 |
| `visiblePixels` | 裁切后仍可见的设备像素矩形 |
| `occludedPixels` | 可见范围内会被其他控件截获指针的设备像素矩形列表 |

例如想按住画面横向四分之一、纵向一半的位置，取 `p = pixels`、`s = deviceScale`，把 `(p.x + p.w * 0.25, p.y + p.h * 0.5)` 分量分别除以 `s` 后传给 `down:`。除以前先核对这个点在 `visiblePixels` 内，且不落在任何 `occludedPixels` 内。滚动或缩放后重新查询，别拿被裁切部分的宽度重新算比例。

## 真实窗口的脚本

在发行目录里运行以下示例。将「演示」和 `composition/2` 换成实际环境名与合成编号。离屏快照默认浅色，深色加 `--nanoui-dark`。真实窗口跟随系统外观。快照像素尺寸随屏幕倍率变化，指针坐标始终按窗口左上角起算的点数填写。

```sh
"Cutrans 0.46.app/Contents/MacOS/cutrans" --studio --silent --environment "演示" \
  --nanoui-dark --nanoui-snapshot="$PWD/窗口.png" \
  --nanoui-script="resize:1000x680;id:composition/2;targets:$PWD/可见目标.json"
```

- `at:256,172` 单击。拖动用 `down:569,400;move:736,400;move:1100,400;up`。画布内按下，在外面松开时用最近一次有效图内位置结束。按 `key:escape` 取消。
- `type:文本;key:enter` 输入后确认。`wait:0.25` 推进 0.25 秒模拟时间，`live:0.25` 运行真实事件循环，后者用于等待播放、后台计算和回复。用 `snap:绝对路径` 留存中间帧。
- 单键用 `key:`，组合键用 `chord:`。整段替换 CUT 可以用 `id:tab/cut;id:cut/text;chord:cmd+a;type:{"amount":0.57};id:cut/commit`。示例适用于只有 amount 的逻辑，实际写入要保留需要的字段和稳定键。全选作用于当前焦点输入框，`type:` 会替换选中内容。脚本用分号分隔动作，输入本身含分号时可改用 MCP 的 write。
- 桌面用 `id:studio/undo`、`id:studio/redo`，检查器用 `id:inspector/undo`、`id:inspector/redo`。舞台的动作有 `id:stage/previous`、`id:stage/next`、`id:stage/aspect`、`id:stage/backdrop`（仅切换[预览衬底](Appearance.md)）。用 `id:transport/play` 播放，来源窗口或已共享控制的跟随者可用 `id:transport/pause` 暂停整条流。归零用 `id:transport/reset`，跳转用 `id:transport/seek`。
- `id:transport/follow` 跟随已有播放。只有一个候选时直接跟随，多个候选时在菜单中选择。默认只读进度，`id:transport/share` 开启共享控制，`id:transport/readOnly` 恢复只读。`id:transport/detach` 脱离跟随，来源继续播放。先读当前可用的动作，再按实际目标操作。
- 嵌套列表里用稳定的行键。例子包括 `id:row/zones/@north/stands/@front`、`id:list/up/zones/@north/stands` 和 `id:field/zones/@north/stands/@front/level`。列表操作还有 `down`、`add`、`remove`。复位用 `reset/字段路径`，动作入口用 `action/动作名`。引用的来源用 `source/字段路径`，素材菜单打开后用 `import/字段路径`。复位只在值偏离默认时存在。选项始终用存储值而不是标题，例如 `option/chain/@a/effect/eq`。打开菜单后再选择 `option/字段路径/候选键`。视图字段以 `view/` 开头，动作参数以 `argument/动作名/` 开头。以 `targets:` 返回的完整标识为准。

MCP 的 `pointer` 使用此前观察编号对应的图像坐标。不要把窗口坐标直接带进 `pointer`，也不要从屏幕尺寸猜合成坐标。

检查播放位置时，先查 `transport/waveform` 和 `transport/ruler` 的 `plot`，按实际绘图区计算时间，再结合窗口报告的 `rulerFirst`、`rulerSpan` 和 `time` 核对[时间轴](Timeline.md)。波形与标尺应在同一个可见区间内指向当前时刻。

更多入口包括 `studio/home`、`studio/plugins`、`studio/workspace`、`studio/newWindow`，`tab/stage`、`tab/inspector`、`tab/cut`、`tab/organize`、`tab/tasks`，`environment/环境名`、`composition/search`、`composition/rename`、`composition/duplicate`、`composition/delete`，`stage/views`、`stage/back`、`transport/ruler`、`transport/wider`、`transport/closer`，`sidebar/group`、`stage/import`，`cut/text`、`cut/commit`、`cut/reload`。舞台工具条上的字段用 `view/field/字段` 和 `view/option/字段/值`，其余字段先用 `view/inspector/more` 展开。面板里的画布用 `canvas/编辑器键` 移到舞台上编辑。在脚本中加前缀 `id:`。不需要猜测未展开菜单中有哪些控件。

选择依赖其他字段时，目标含来源。例如 `id:option/cue/stand:/zones/@north/stands/front` 指向 north 的 front 灯架，`id:option/clip:#7/notes/key` 指向 7 号来源 notes 集合的 key。替换来源后，要重新列出目标。不要用旧界面上的键编辑新来源。

## 定位画布

用 `--nanoui-script="targets:$PWD/可见目标.json"` 查询当前可见目标。以下是桌面编辑器的约定。实际画面用 `role=image`、`action=editSurface`。只有支持手势的编辑器才会响应编辑操作。用 `bounds/<画面标识>` 查看外层容器，容器不响应操作。画面矩形已经扣除了画布服务留出的空白。

| 位置 | 画面标识 |
| --- | --- |
| 主舞台 | `image/stage` |
| 同窗的独立预览 | `image/<预览实例键>` |
| 独立完整编辑器 | `surface/<所在合成>/<目标合成>/<插件>/<编辑器键>/standalone` |
| 嵌入编辑器 | `surface/<所在合成>/<目标合成>/<插件>/<编辑器键>/root.位置<引用路径>` |

编辑本合成时两个合成号相同，末尾没有引用路径。位置从布局根 `root` 开始，每层附加一个从零开始的 children 下标，隐藏前面的控件不会改变下标。引用路径中的 `@键` 跟随对象，列表换序后仍指向同一行。

例如 `surface/5/3/ct.fx.equalizer.editor/main/root.3.2/tracks/@one/inserts/@effect/processor` 在 5 号混音器内编辑 3 号 EQ。按目标和引用路径筛选，重复嵌入时再看布局位置。单独的 `canvas/<编辑器>` 按钮会跳到舞台，按钮在画面以外。切换对象后重新查询。时间分支尚未确定时只提供进入来源的 `locate/` 按钮。

## 编辑器提供的图内目标

图像在窗口里占多大，由画布决定。图像内部推子的手柄在哪儿，只有编辑器知道。编辑器可让 `ct_draw` 返回包含 `output` 的对象，并提供 `targets` 和 [plot](Geometry.md) 中的至少一项。`output` 是本次完整的 `image` 或含图像的 `av` 结果。`targets` 是数组，可以为空。无需发布这两项时，直接返回图像或音画。只请求声音时不提供图内目标或绘图区。

用 [Zig 画布](Canvas.md) 时，`r` 用绘制手柄时的逻辑点矩形。下例会把它转换到原图像素、裁去越界部分，完全不可见时略过。

```zig
const t = b.targets(c) orelse return null;
if (!t.add(.{ .key = "/gain", .action = "drag", .rect = r,
    .value = c.get(values, "gain"), .unit = "dB" })) return null;
return t.output();
```

用 C 接口时直接填原图像素。返回音画时把下面的 `image` 换成完整音画结果。

```c
// 在 ct_draw 里，image 是已经绘制好的图。这里示例的图至少为 136 × 92 像素。
CTV reply = c->object(c), targets = c->array(c), grip = c->object(c);
if (!reply || !targets || !grip) return NULL;
c->put(c, grip, "key", c->str(c, "/tracks/@lead/gain"));
c->put(c, grip, "action", c->str(c, "drag"));
c->put(c, grip, "x", c->num(c, 112));
c->put(c, grip, "y", c->num(c, 80));
c->put(c, grip, "w", c->num(c, 24));
c->put(c, grip, "h", c->num(c, 12));
c->put(c, grip, "value", c->num(c, -6));
c->put(c, grip, "unit", c->str(c, "dB"));
c->append(c, targets, grip);
c->put(c, reply, "output", image);
c->put(c, reply, "targets", targets);
return reply;
```

每个目标只含下表中的字段。坐标、绘制和 `ct_interact` 应共用一份几何计算。编辑器负责保证矩形中心能命中对应动作，按下后仍要记住稳定对象键。宿主检查结构、范围和重复项，原样转发，动作名称不会触发自动提交。

| 字段 | 约定 |
| --- | --- |
| `key`、`action` | 必填非空字符串。两者在同一张图内组合唯一。给嵌套对象保留父键，重复出现时还要区分具体位置。动作由编辑器解释 |
| `x,y,w,h` | 必填有限数字，可带小数。从编辑原图左上角起算，向右、向下为正，单位为像素。左、上边界包含，右、下边界不含。宽高均为正，矩形完整落在原图内 |
| `label`、`unit` | 可选非空字符串，分别是显示名称和数值单位 |
| `value` | 可选有限数、字符串或布尔值，表示画面上当前显示的值 |

`observe` 默认返回与交付裁框相交的前 64 个目标。已知键时直接传 [targetQuery](Frames.md#按需查图内目标)，无需翻找。下例在当前连接自己的观察图上找到推子，按下再取消。

```python
# scope 包含 space、observer、viewId。i 和 editor 为当前合成号和完整编辑器标识。
r = c.call("observe", **scope, id=i, editor=editor,
           targetQuery={"key": "/tracks/@lead/gain", "action": "drag"},
           request={"width": 640, "height": 360}, delivery={"encoding": "none"})
g = next(item for item in r["targets"]
         if item["key"] == "/tracks/@lead/gain" and item["action"] == "drag")
x, y = g["x"] + g["w"] / 2, g["y"] + g["h"] / 2
if r["pointer"] and not r["preview"] and r["observation"] > 0:
    stroke = dict(scope, observation=r["observation"])
    c.call("pointer", **stroke, phase="down", x=x, y=y)
    c.call("pointer", **stroke, phase="cancel")
```

[frame.get 和 frame.point](Frames.md) 使用同一张原图的目标。若从交付图上的某一点出发，先用 `frame.point` 换回原图坐标。若已有目标矩形，上例算出的中心就是原图坐标，无须再换算。图内目标随观察图保存，不进入合成、投影或编辑器设置。其他连接需要用自己的 `observe` 取得有效的手势编号。

桌面开启 `frame.watch` 后，按 `frame.list` 的 `desktop`、观察者、视图、合成和编辑器定位实际显示的图。用 `surface` 匹配窗口中具体的画面控件，例如 `image/stage`，再用 `frame.get` 取该帧的 `targets`。窗口脚本的 `targets:` 另给出画面控件的 `pixels` 和 `deviceScale`。

设原图宽高为 `W=sourceWidth`、`H=sourceHeight`，完整画面设备像素矩形为 `p=pixels`，倍率为 `s=deviceScale`。图内点 `(x,y)` 对应的窗口点为 `((p.x + p.w*x/W)/s, (p.y + p.h*y/H)/s)`。先核对画面和控件仍是同一次布局，设备像素位置在可见区且没有被遮挡，再发窗口指针操作。桌面登记的图只供复看，不附带可借用的手势编号。

## 多层引用

在检查器展开相应列表后，以 `source/tracks/@base/clips/@intro/source` 一类稳定路径进入来源。举例中的轨道键为 base，片段键为 intro。用 `stage/back` 回到原位，`stage/syncBack` 按来源游标反查。在歧义面板可见时选择 `navigation/choice/0` 或 `navigation/cancel`，只打开来源可用 `navigation/openOnly`。先查询当前帧目标，控件只在操作有效时出现。切换后重新观察画面并使用新的观察号。

<!-- generated navigation -->
### 连续进入两层并移动游标

跳到 8.5 秒的完整步骤为 `id:transport/seek;type:8.5;key:enter`。选中来源后桌面可能切回舞台，下一次进入前用 `id:tab/inspector` 重新打开检查器。

假设当前合成和下一层都用 `/source` 直接引用唯一来源，两步均无歧义。下列参数演示从最内层移动游标，再按映射连续返回两层。若脚本还需先选中 3 号合成，就在双引号内最前面加 `id:composition/3;`。

```sh
--nanoui-script="id:tab/inspector;id:source/source;id:tab/inspector;id:source/source;id:transport/seek;type:8.5;key:enter;id:stage/syncBack;id:stage/syncBack"
```

查看当前控件用 `targets:绝对路径`。对于带列表的逻辑，先展开相关行，再按实际稳定路径替换 `id:source/source`。命中多个分支时先在歧义面板选定一个。
<!-- end navigation -->

## 证明编辑发生在慢回调期间

先让窗口写出 `targets` 文件，外部测试程序等文件出现，再建立各自独立的 attach 连接。脚本用 `live` 给这些操作留出时间。插件测试版在回调入口和出口分别记录一次时间，记录写到标准错误流，勿写入作品。测试程序用同一时钟核对，另一连接实际读到新值和修订的时刻应在两个记录之间。脚本预留的等待时间不能计为单次编辑延迟。仅看最终截图无法证明操作发生在回调内。

## 现场管理

在视图文件面板选择 `viewFiles/entries`，通过 `viewFiles/entry` 输入新名称，`viewFiles/store` 建立当前副本。已有现场可使用 `viewFiles/recall/现场名`、`viewFiles/editEntry/现场名`、`viewFiles/default/现场名`、`viewFiles/via/现场名`。路径绑定需要先进入来源。忘记非当前现场依次选 `viewFiles/forgetEntry/现场名` 与 `viewFiles/confirmForget/现场名`。先查询实际窗口的 targets，核对显示名与现场。
