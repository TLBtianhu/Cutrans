# Cutrans 0.46 · 公开界面约定

先读[独立服务与首次安装](Frontends.md)和[观察者与视图](Views.md)。0.46 的 GUI、MCP、Schema 呈现、Canvas 取景和编码器都需单独安装。只有基础命令 run 和首页可直接用于空机安装。业务插件继续使用单一投影及公开逻辑声明，作品不记录所选 GUI。

用 `plugin.json` 中的逻辑 Schema 定义作品字段，`ui` 只决定如何布置这些字段。GUI 和 MCP 使用相同的校验与提交。界面节点不占合成编号，不产生额外投影。作者无需链接 NanoUI 或另写 MCP 处理程序。打包与连接见[入门](../README.md)。

## 三种写法可自由组合

系统控件由宿主统一换肤。局部自绘可使用[公共画布](Canvas.md)的网格、曲线和选区，也可单独取语义调色板。主题只影响[编辑辅助绘制](Appearance.md)，不能影响手势命中、素材和投影。

1. 省略 `ui`。宿主按逻辑 Schema 生成属性表，自动处理字段类型、单位、上下限、复位、拖动、键入和选择。用 actions 声明动作。普通参数只定义一次。
2. 需要自定布局时，在清单顶层加一个 `ui` 节点。节点只引用已有字段或动作。覆盖布局时按声明显示，通用检查器仍可查看完整逻辑。
3. 专业区域在布局里放 `canvas`，可固定使用本包的编辑器，或提供可选位置让其他包参与。自绘只占分配的矩形，其余界面继续用公共组件。按下、拖动、松开均针对同一个观察图。使用和独立编辑器完全相同的 ct_draw 和 ct_interact。

### 属性面板先测量，再生成控件

[工作区](Workspace.md)的 `properties` 占据父容器分给它的区域。桌面先排好外框，扣除外边距、状态条和需要显示的结果栏，再把面板的宽高传给 [schema 服务](Frontends.md#schema-和-canvas)。单位为窗口逻辑点。这个矩形包含面板自己的标题栏与内边距。宽高都是正数。区域尚未测出或已收起时，桌面暂不调用服务，也不挂载表单控件。显式指定 `properties.layout` 时，桌面直接校验并使用指定的布局。

例如，切到较宽的检查器时，可以根据 `width` 把一列改成两列。桌面校验返回的字段、动作和画布，再按实际可用宽度分配各列，过窄的行会纵向排列。滚动时只挂载可见控件和少量相邻行。服务只根据收到的声明、尺寸和主题决定布局。相同输入的结果可能复用，往返两个尺寸、改字段值或滚动都不能依赖服务再被调用。换包、换主题或尺寸变化后，桌面按新输入选择布局。控件读取的值和候选仍随作品更新。

用[窗口脚本](Automation.md)缩窄窗口后，检查退出报告里的 `properties`。未挂载时为 null。挂载时 `width`、`height` 是工作区分给该组件的尺寸，`visibleWidth`、`visibleHeight` 是与各层裁切区相交后的尺寸，`panelWidth`、`panelHeight` 是传给表单的尺寸。`minWidth`、`minHeight` 是容纳常用工具和一行字段的建议下限。`overflowX`、`overflowY` 表示可见区相对分配尺寸或建议下限还差多少点。`scrollY` 和 `scrollMaxY` 是主表单当前纵向偏移与最大偏移。列表内部有自己的滚动，单独滚动列表不改变主表单的偏移。内容长但滚动可达时，最大偏移可以大于零，溢出仍可为零。

先查 `layoutIssue` 中的提供者、目标和字段路径，修正声明错误。声明有效但溢出时，给组件增加空间或减少并排的兄弟节点。需要核对某个按钮时，用 `targets:` 检查它的实际可见矩形和遮挡范围。

### 组合示例

```json
{
  "kind":"column",
  "children":[
    {"kind":"group","title":"监听","collapsed":false,"children":[
      {"kind":"row","children":[
        {"kind":"field","path":"/gain","control":"slider"},
        {"kind":"field","path":"/mute","control":"toggle"}
      ]},
      {"kind":"field","path":"/mode","control":"segments"}
    ]},
    {"kind":"list","path":"/notes"},
    {"kind":"field","path":"/notes/@/pitch","control":"knob"},
    {"kind":"action","name":"center","args":{}}
  ]
}
```

路径从本合成的逻辑根开始。带 `identity:true` 的对象数组通过稳定键寻址，例如 `/notes/@n1/pitch`。裸 `@` 代表已选行。对于 `/tracks/@/clips/@/pitch`，先在 `/tracks` 选中轨道，再到 `/tracks/@/clips` 选择片段。宿主从片段所在的完整路径还原轨道键，在手势开始时把两处 `@` 都固定下来。即使另一窗口重排了列表，写入仍针对原片段。普通数组按下标取值，例如 `/points/0`，不能使用 `@`。选中状态只存在于观察者的视图中。

| kind | 属性与行为 |
|---|---|
| column、row | 非空 children 数组，纵向排列或等宽横排，可嵌套 |
| group | 非空 title 和 children，可选 collapsed，默认展开。折叠只影响当前观察者 |
| field | 必填 path，control 缺省 auto。number、integer 可用 number、slider、knob，滑杆和旋钮需要 min 与 max。boolean 用 toggle。带 enum 的 string 可用 segments 或 menu，普通 string 用 text。local 可用 menu。对象和带 identity 的数组不能直接绑定为 field |
| list | path 指向带 identity 的对象数组，显示 label，选择按行键保持 |
| action | name 指向已声明动作。有参数且省略 args 时先打开参数表单。显式传 args 对象则直接执行，缺少的参数按字段默认值补齐。无参数的动作直接执行。各入口调用同一 ct_action |
| canvas | editor 或 slot 二选一，规则见下方。height 是 48 至 1024 的整数逻辑点。绘制实际尺寸见 c->request |

### 把同一编辑器用在工作区和局部

使用本包的固定画布时，`editor` 写本包声明且以本合成为目标的完整包名和键，例如 `demo.dial/main`。需要容纳第三方编辑器时，只写一个位置名 `slot`。位置名由布局作者与编辑器作者约定，宿主不认识它的业务含义。

例如，混音器在同一时间轴的处理器字段下留一块画布，供效果器提供自己的调节面板。

```json
{"kind":"canvas","slot":"processor","path":"/tracks/@/inserts/@/processor","height":160}
```

`path` 使用和 field 相同的选中行规则，指向一个 `ref` 字段。这里的编辑目标是选中轨道引用的那份合成。调节它，所有引用这份效果器的位置都会听到变化。若只想编辑当前合成，可以省略 path，例如 `{"kind":"canvas","slot":"meters","height":128}`。画布只承载一个目标。引用为空、没有唯一目标或找不到匹配的编辑器时，仍可用布局中的字段和通用检查器。

效果器本身或第三方编辑器包声明下列入口。第三方包仍须 `requires` 目标包，外层布局不写编辑器包名，也无需反向依赖。

```json
{
  "editors":{"tone":{
    "target":"demo.tone","slot":"processor","title":"音色",
    "as":"image","pointer":true,"schema":{"type":"object","fields":{}}
  }}
}
```

按目标合成的插件名和 slot 一起匹配，首选 `primary:true`，同级按完整编辑器标识排序。独立工作区按目标列出编辑器。仅供局部使用的入口可写 `"embeddedOnly":true`，不显示在工作区的独立编辑器菜单。MCP 用 `editors(space, id, slot="processor")` 查询这个位置的候选。id 是编辑目标的编号，省略 slot 时返回包括局部编辑器在内的全部入口。用返回的完整标识和目标合成编号直接观察及交互。每处画布各自维护观察者、视图和手势，逻辑修改走目标合成的一次事务。界面停用、卸载或替换不改作品引用。

引用目标的局部画布是目标合成的独立参数视图。`locate:"identity"` 时沿用外层位置，`locate:"origin"` 使用空位置。自定义映射或未声明映射时，面板会提示先[进入来源](Location.md)确认位置和分支，避免默默选择错误位置。修改局部画布只在该区域预览，松手提交后下游读取新值。

声库头像、标题等普通候选内容来自[资源声明](Resources.md)。仅为菜单提供数据时无需注册编辑器。

### 只显示有关的参数

任何节点都可以加 `when`。它指向一个选项或开关字段，取值在 `is` 里时才显示这个节点。

```json
{"kind":"field","path":"/chain/@/width","control":"slider",
 "when":{"path":"/chain/@/effect","is":["width"]}}
```

隐藏不会改动或清空任何值。同时选中多个对象时，只要有一个用得到就会显示。通用检查器始终列出全部字段。写错路径或取值会报 `InvalidUiCondition`。

### 默认界面替你做的事

- 列表按行数伸缩，最多约五行，再多就滚动。打开面板时先选中第一行，选择不产生修订。
- 数字、开关和选项偏离默认值时才出现复位图标。引用、素材和没有默认值的文字不显示复位，直接改选或清空即可。
- 素材字段的菜单第一项是「导入文件…」，也可以把文件拖到字段上。导入和连接是两次修订，撤销一次只断开连接，文件仍在环境里。
- 引用字段旁有箭头，在工作台里会打开来源合成，舞台左上角可以返回。
- 输入文字时点别处会提交，内容不合法则放弃。按 Esc 放弃。

### 数值精度与定位候选

数值字段的 `unit` 定义读数单位，不会改变数值或自动换算。用 `display.decimals` 指定常规小数位数（0 到 15，number 默认 2，integer 默认 0），用 `display.sensitivity` 指定拖动灵敏度。显示位数不限制输入精度，也不决定拖动的步长。多选拖动时，若不同的上下端点在常规位数下看起来相同，公共控件会增加显示位数。读取或再次编辑仍用未格式化的值。

[定位](Location.md)中，`t` 和 `until` 用秒，`x` 和 `y` 用观察图像素。候选列表按同一组数值的间隔调整显示位数。例如五个位置相距 0.0001 秒，列表能分别显示 0.0000 到 0.0004 秒。选择第五项发送 `choice:4`，时间标尺可读到 0.0004 秒。插件无须给位置拼接时间文字。

分支的 `branch` 是稳定标识，可另给 `label` 说明其含义。标题相同时，仍要能分辨不同的分支。公开成员同时标出 `member.collection` 与 `member.key`。选择时使用原候选下标，不能根据标题或四舍五入后的时间反查对象。

### 写完布局先核对声明

在 SDK 根目录运行 `python3 -B pack.py example/demo.dial --check --lib example/demo.scale`。把两个目录换成自己的合成和依赖目录，可重复传入 `--lib`。工具只读取声明，不执行插件或启动 Cutrans。详细范围和缺少依赖时的返回见[独立模拟说明](Mock.md)。

例如滑杆绑定的字段没有上限，诊断会包含包名、`ui.children[0].control`、具体绑定的路径和 `UiControlNeedsBounds`。先补齐字段的 `min`、`max`，或改用不需要范围的 `number`。动作有必填的局部选择时，使用 `{"kind":"action","name":"copy"}` 打开表单。若显式写 `"args":{}`，检查器会要求各必填参数有合法默认值。

### 局部自绘示例

在自己的合成清单里增加这两个属性。假定包名为 demo.dial。

```json
{
  "ui":{"kind":"column","children":[
    {"kind":"canvas","editor":"demo.dial/main","height":160},
    {"kind":"field","path":"/amount","control":"slider"}
  ]},
  "editors":{"main":{"target":"demo.dial","title":"刻度盘","as":"image","pointer":true,
    "schema":{"type":"object","fields":{"guides":{"type":"boolean","default":true}}}}}
}
```

见 [Zig 示例](../example/demo.dial/plugin.zig) 和 [C 接口](../api/Cutrans.h)。ct_draw(c, values, view) 返回 width × height × 4 字节 RGBA8，左上为原点，逐行排列，可通过 c->preview(c) 读取当前投影。ct_interact(c, values, view, event, gesture) 收到 phase 为 down、drag、up，事件 x、y 属于绘制图像像素，width、height、pressure、t 分别为画幅、笔压和秒。回复可含完整 values 或 action（name、args），还可含 view、gesture。gesture 本次按下独享，初值为空对象。只读输入要 clone 后修改。未声明 pointer 的编辑器只显示画面。

在画内按下才开始手势。拖动可以试算，松手最多提交一次。图外松手沿用最后有效的画内坐标和笔压，Esc、失焦和断开取消。视图和手势不写入合成。第三方编辑器声明 target 和 requires，其读写以目标插件公开的逻辑 Schema 为准。引用一个合成只能得到其投影。


## 新建和空白状态

桌面从「新建」面板创建合成，也会给列表添行。必填的 `ref`、`member`、`local` 若没有默认值，会先接上当前打开的合成，否则接第一个可用的候选，`member` 从刚接好的来源里选。同一列表里已用过的来源排在后面。找不到候选时不创建，并用字段的 `title` 说明缺什么。MCP 的 `create` 不自动接线，请明确给值。

根字段里只有一个 `asset`、其余都是标量的合成，内容就是一个文件。`asset` 为空时，舞台显示字段的 `title` 和 `description`，提供选择文件和拖入。请在 `description` 里写明接受什么文件，以及留空时输出什么。

## MCP 与事务

通过标准输入输出运行 `cutrans mcp --isolated`。独立测试请用一个空的 CUTRANS_HOME 绝对路径。先 initialize，再 tools/list，调用 install(path)、env.create(environment)、open(environment) 得到 space。create(space,plugin) 得到 id。discover(plugin) 返回插件声明。read 读逻辑，observe 取投影，preview 与 patch 都接收 space、id、revision 和 patches。preview 只试算。write 提交完整 values，batch 原子提交多组编辑。重排后仍按按下时对象身份合并。不同字段可并入，同一字段不同值明确报冲突。action 的 name 和 args 取自清单。undo 和 redo 以空间为单位。

下面的例子假设已经创建了 `demo.dial`，会话和合成编号分别为 `c`、`space`、`id`。只想先看结果时用 preview。正式提交沿用相同的补丁和最初读到的修订号。

```python
item = dict(space=space, id=id)
old = c.call("read", **item, path="/amount")
edit = dict(revision=old["revision"], patches=[
    dict(op="replace", path=old["stablePath"], value=0.625)
])
trial = c.call("preview", **item, **edit)
c.call("patch", **item, **edit)
assert c.call("observe", **item)["value"]["fraction"] == 0.625
```

列表的稳定键见[投影内对象和逻辑路径](Objects.md)，交互见[手势示例](Gestures.md)。[模拟范围](Mock.md)列出了需要真实桌面检查的步骤。
