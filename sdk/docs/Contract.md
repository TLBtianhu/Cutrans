# Cutrans 0.49.0 公开接口 · ABI 49 · 构建 116

选择实现使用[公开调用约定](Capabilities.md)，固定库使用[类型化函数声明](Calls.md)。同一任务内的包身份各自独立。

调用公共库时按[调用身份](Calls.md)传递上下文。实例归属和计量见[运行实例](Instances.md)，准备代码和取样见[预热](Preparation.md)。

ABI 49 的 [运行实例](Instances.md) 供插件按需创建、共享或独占借用可重建的对象。调用表中的 `memory` 属于当前调用。创建和析构收到独立的实例分配器，`hintBytes` 为可选的预检提示。已有私有状态和投影缓冲的职责见该页首表。

调用表末尾的 `outputWrite` 和 `outputReset` 供[文件输出动作](Output.md)使用。操作方在 `job.start` 用 `output` 指定尚未存在的新目录。插件提供文件名和内容，宿主在全部成功后发布目录，作品中不保存导出路径。


这份 SDK 与同批应用、运行组件配套。清单的 `abi` 必须是整数 49。打包、安装和运行都按这一版校验。磁盘交付使用完整的 [环境文件夹](Environments.md#环境文件夹)，格式为 `cutrans.environment/1`，运行时内存快照为 `cutrans/49`。开发期可直接使用符合接口和依赖的本地插件。手动启停由使用者决定，作品依赖从内容推导。

[Zig 入口](../api/Cutrans.zig)使用[公开回调表](../api/Cutrans.h)中的类型。作者在 [pack.py](../pack.py) 打包时和宿主安装时使用相同的[清单检查规则](../validator/manifest.zig)。[protocol.py](../protocol.py)定义工具字段、默认值与取值范围。运行 `python3 -B protocol.py --check` 可在 SDK 根目录离线核对生成的声明和说明。连接运行时后用 `Client.tools()` 核对实际工具表。

**现场与取景**　一个观察者可以开多个视图，各视图内可为同一合成保留多份[现场](ViewFiles.md)。现场是一份可重新打开的编辑状态。用 view.store 复制角度，view.bind 决定从哪条引用进入时使用它。行业含义留在编辑器自己的 schema 或共享状态类型中。只在作品摄像机或参数本身改变时修改 CUT。按[绘图区](Geometry.md)发布本次实际画图的边界，交互沿用按下帧的映射。无需向宿主登记坐标轴或业务类别。

**0.49 视图文档**　[独立保存、文本编辑与进程恢复](ViewFiles.md)。临时视图可按需绑定文件。编辑器可拆成独立包，只在需要它的观察者处加载。

[0.49 目标与位码约定](Platforms.md) · [公共计算库](Portable.md)

**编辑状态与引用**　编辑器用 [bindings](Editor.md) 显式绑定[具名视图](Views.md)中的实例。类型由提供包的 viewTypes 声明。同类型可有独立实例。位置是插件解释的对象，使用 [locate](Location.md) 沿具体的引用路径映射。取样参数以[格式请求](Observation.md)为准。更换入口和复看旧帧都不改变作品。

**0.49 的入口**　先看[根界面及控件](Workspace.md)、[独立观察面](Surfaces.md)和[安装与替换](Availability.md)。GUI 可以从一个按钮开始，任意组合多个独立视图。界面的局部状态交给 route，选中和游标交给观察者的具名视图，作品值只通过公共编辑事务修改。不要把默认供应商写进 requires。使用服务时在 uses 写接口名，只有真正依赖特定实现或类型定义才在 requires 里写包名。

开发者可用公开 SDK 在独立目录构建代码。先在空配置试装自己的入口，再用命令行和 GUI 接手同一份视图。用第三方实现替换默认提供者后卸载原件，核对重开、编辑、导出和撤销。播放性能分别记录首次请求、预热后的绝对时刻和实际提前计算次数，见[播放约定](Prefetch.md)。

先读[独立服务与首次安装](Frontends.md)和[观察者与视图](Views.md)。0.49 的 GUI、MCP、Schema 呈现、Canvas 取景和编码器都需单独安装。只有基础命令 run 和首页可直接用于空机安装。业务插件继续使用单一投影及公开逻辑声明，作品不记录所选 GUI。

第一次打包见[三个可运行的示例](../README.md)。字段约束和入口签名分别见[清单规范](Spec.md)和[回调表](../api/Cutrans.h)。

- **插件与合成。** 插件先声明格式、函数、合成类型、播放器或编辑器，可只提供其中一项。合成是某一类型的实例，类型名就是包名。作品只保存逻辑值与正在使用的[资源](Resources.md)引用。
- **下游与编辑器。** 通过 `ref` 只能取得上游的唯一[投影](Projection.md)及其公开目录。引用者按自己的时间关系取样并负责[定位](Location.md)。第三方编辑器针对目标的公开 Schema 读写逻辑，取景、工具和手势只属于视图。
- **取值与提交。** 宿主按实际访问记录依赖。取稳定对象用 `c->byKey(rows,key)`，取当前位置用 `c->at(rows,i)`。改行时先浅复制数组，再用 `c->setByKey(c,copy,key,row)`。见[对象与事务](Objects.md)。
- **计算与观察。** 同一计算可服务多个[观察者](Observation.md)，每位观察者独立选择等待方式和[帧交付](Frames.md)。计算可能并发、取消或重复执行。插件遵守[资源寿命](Delivery.md)，结果不依赖缓存命中。

## 编辑器

```json
{
  "abi":49,"name":"desk.gain","title":"独立增益台","requires":["studio.sound"],
  "editors":{"strip":{"target":"studio.sound","title":"增益台","as":"image","pointer":true,
    "schema":{"type":"object","fields":{"zoom":{"type":"number","default":1}}}}}
}
```

editors 是本地键到编辑器声明的映射。本地键使用合法包名字符。target 为本包或 requires 中直接列出的合成包。外部编辑器只需该包公开的 schema、actions、projection 和所用格式约定。as 为 image、audio 或 av。提供声音的编辑器可用 `presentation.monitor:true` 开启[视图试听](Monitoring.md)。临时静音只改该视图，作品逻辑决定下游投影。可声明 primary:true 作为首选，首选相同时按完整标识排序。任何包可声明多个编辑器，无编辑器不影响合成计算。删除独立编辑器无需改写作品。

绘制和交互仍用 ct_draw、ct_interact。c->editor 是当前编辑器的完整标识，例如 desk.gain/strip，多入口按此分派。values 是目标合成只读逻辑，view 是当前编辑器独立设置。c->preview 读取当前目标的唯一投影。编辑器能依声明读目标的引用和素材，不允许遍历其他合成的逻辑。使用库函数需由实现包声明依赖。ct_interact 可返回 values、view、gesture，也可以用 action 代替 values，调用目标包中声明的同步动作，如 {"action":{"name":"align","args":{}}}。一次只能指定一种逻辑修改。校验、并发合并、落盘、撤销由目标合成的正常事务处理。

使用 `ui` 声明布局。画布节点用编辑器的完整标识，例如 `desk.gain/strip`。窗口与 MCP 使用同一份逻辑 Schema 和提交规则，详见[界面约定](Interface.md)。时间尺、游标和指针拾取可共用[时域映射](Timeline.md)。调整视图或工具不进入作品。

## 结构化投影

```json
{"collections":{"stations":{"title":"测站","hierarchy":true,"fields":{"height":{"type":"number"}}}}}
```

上面是格式声明中的一段。生产者在包清单中声明
```json
{"publish":{"stations":{"path":"/rows","parent":"group","fields":{"height":"metres"}}}}
```
path 指向顶层 identity 数组。目录按来源顺序输出 $id、name 及公开的标量字段。fields 按公开名映射到行内同类型的 string、integer、number 或 boolean。hierarchy:true 时必须用 parent 指定行内指向同一数组的 local 字段，目录统一返回 parent，根节点为空串。分组无环，移动不改变身份。没有附加字段时省略 fields，无层级时省略 parent。映射层不读取媒体或执行渲染。

若处理前后沿用相同的测站目录，可声明 `{"publish":{"stations":{"source":"/input"}}}`。`input` 必须是本合成顶层的必填 ref，format 写成与 projection 相同的单个字符串。每个集合独立选择本地 path 或上游 source。写 source 时该项不能再写其他字段。宿主沿引用逐层找到同名集合，保留全部公开描述和顺序。处理后的实际读数仍由本合成计算。见[沿用来源的目录](Projection.md#沿用来源的目录)。

c->catalogQuery(c,id,collection,query) 提供目录子集。c->catalog 读取整个目录。c->selectKeys(c,"/rows",query) 在本合成 identity 数组上返回选中键的字符串数组，随后按键读取所需字段，宿主记录实际使用的内容。selectKeys 记录选择本身，只有入选键或它们的相对顺序改变才令该选择失效。catalogQuery 还观察返回的公开描述符。局部读与上游采样共用依赖校验。

query 可为空。keys 为可选的键数组，省略或空表示全部，未知键不入选。parent 表示直接子节点过滤，空串选择根，局部查询可用 parentField 指定分组字段，默认 parent。目录查询固定用公开的 parent。用 field 指定数值字段，配合 from 和 until 取半开区间 [from,until)，两端可单独省略。多种条件取交集，按来源顺序返回。选择不隐含前后过渡、侧链、裁剪等业务依赖，生产者按需读取相应数据。

## 统一候选

ref 按格式和引用图过滤，member 按实际来源的公开目录，local 按本合成内的目标数组，asset 按当前环境，enum 按声明。候选是当前时刻的结构约束，最终在整笔事务上核对引用图、字段和业务校验。批量修改可以同时断开旧连接并添加新连接。
