# 0.49 插件接口承诺

先读[独立服务与首次安装](Frontends.md)和[观察者与视图](Views.md)。0.49 的 GUI、MCP、Schema 呈现、Canvas 取景和编码器都需单独安装。只有基础命令 run 和首页可直接用于空机安装。业务插件继续使用单一投影及公开逻辑声明，作品不记录所选 GUI。

[公开接口](Contract.md)说明插件和合成的关系。[打包与模拟](../README.md)提供最小示例。0.49 使用 ABI 49，交付时请配套使用同一构建的 SDK、应用和运行组件。

[工具目录](Tools.md)列出每个 MCP 操作的签名和定位字段。离线执行 `python3 -B protocol.py locate` 可查看与 `tools/list` 一致的完整定义。

每个包提供一份 `plugin.json`。有可执行入口时选择 `plugin.zig`、`plugin.c` 或仅用于 macOS 的 `plugin.m`。独立纯函数库可打成跨平台共用的 [portable64 位码](Portable.md)。其他可执行入口按目标打包，多个平台可[共用同一分发目录](Bundles.md)。命令见[打包与模拟](../README.md)。清单中的 `abi` 为 49，二进制接口以 [Cutrans.h](../api/Cutrans.h) 为准。[Zig 封装](../api/Cutrans.zig) 直接使用该头文件产生的类型。模块只实现自己声明的入口。

合成包定义作品逻辑和唯一投影。编辑器可以随合成提供，也可由别的包提供。播放器按投影格式工作。比如画布和木偶都交付 `ct.layers` 时，一个播放器能显示两者，专门编辑画布笔触的工具则指向画布的合成包。

|清单字段|含义|
|---|---|
|abi, name, title, description?|49、全局名、公开标题和说明|
|icon?|这个包是关于什么的，取 `image film sound voice music keys mixer layers brush shape cube caption figure cut effect spark motion extract number document` 之一。各平台自己配图，写错会报 `UnknownIcon`。省略时按结果类型选图|
|services?|本包提供哪些服务。名称组成非空数组，多个服务共用 `ct_service`，按请求中的 `service` 区分。|
|uses?|本包按名使用哪些服务。名称组成非空数组，省略表示没有这项声明。服务实现由运行端选择。|
|requires?|本包必须使用的具体包名数组。提供格式、链接函数、第三方编辑目标等所依赖的包写在这里。|
|link?|requires 的子集。把这些库连同其 link 依赖交给 LLVM 联合优化。调用方用 Zig extern fn 或 C extern 原型，签名必须一致。其余库经 symbol 按包名调用|
|data?|要打开其文件的数据包名数组，例如语音模型。数据包没有代码，可以暂时没装，不写进环境的插件对照表。见[附带文件](#附带文件和数据包)|
|frameworks?|使用的 macOS 系统框架名数组，例如 `["CoreGraphics","CoreText"]`。目标必须为 aarch64-macos|
|ui?|可选的[界面布局](Interface.md)，通过路径使用同一份 Schema，省略时自动生成属性表|
|presentation?|可选的 JSON 对象，随 `monitor.presentation` 交给[工作区 GUI](Workspace.md)。字段含义由 GUI 约定，缺失或不识别时仍应能编辑。提示不得影响作品、投影或插件依赖|
|viewTypes?|按本地类型键公开[可复用的视图状态](#视图状态类型)。每个值是一份对象 Schema，可以只声明类型，没有合成、服务和可执行入口|
|formats?|格式名到描述对象的映射。每项可写 collections（命名对象集合）、request（对象 Schema，定义全部采样参数）、present（默认 opaque，另可取 value、bytes、image、audio、av）、entry（按动作选择实现时的导出函数名）|
|implements?|将格式名映射到 `{args}`。args 为本实现的参数对象 Schema。按格式声明的 entry 导出函数。见[按动作选择实现](Capabilities.md)|
|publish?|声明每个公开集合的目录。每项为 `{path, fields?, parent?}` 或 `{source}`，见下文|
|exports?|声明包内可选资源对象。每项为 `{format,title,path,description?,avatar?,preview?}`。见[资源对象](Resources.md)|
|projection, schema|一起出现时声明可创建的合成及唯一投影，需要 ct_render|
|player?|{"for":"格式名","as":"image"}，需要 ct_play。as 取上述非 opaque 终端名。展示方式不约束中间投影|
|actions?|动作名映射到 `{title, args, description?, background?, output?, capability?}`。args 为对象 Schema。capability 是本次要选择实现的格式名。background 为 true 时在后台执行，才可声明 output 为 true 以支持[文件导出](Output.md)。提供 ct_action|
|editors?|编辑器键映射到 `{target, title, description?, as, schema, bindings?, presentation?, pointer?, slot?, embeddedOnly?, primary?, tools?, focus?}`。目标为合成包名，跨包须直接列入 requires。as 取 image、audio 或 av。实现 ct_draw，声明 pointer 为 true 时还须实现 ct_interact。可选的 presentation 对象中，monitor 是固定布尔值，省略为 false，仅 audio、av 可启用[监听](Monitoring.md)。布局提示可按私有布尔或枚举字段用 `{field,cases}` 选择常量，transport 的值须为布尔值。GUI 收到展开后的 monitor.editorPresentation。详见[编辑器约定](Editor.md#谁来画标尺)|

例如桌面入口可以同时提供一种服务，使用另外两种服务。

```json
{"abi":49,"name":"example.desk","title":"操作台","services":["gui"],"uses":["schema","canvas"]}
```

仅提供服务的包可以声明 `uses`。服务名区分大小写，符合 `[A-Za-z][A-Za-z0-9_.-]{0,179}`。多个包可以实现同名服务。同一个包里，`services` 和 `uses` 各自不可重复，两个数组也不能包含相同的名字。若同包自己实现了画布，可以声明 `"services":["gui","canvas"],"uses":["schema"]`。包内直接调用共用函数即可。校验报错中的 `uses[1]` 表示请求的第 2 个服务。

服务名与包名分开解析。打包器按 `requires` 检查包依赖，按 `uses` 检查服务名称。上例无需把具体画布包放进 `--lib`，也不会把某个默认画布包固定到收据中。缺少提供者时的处理和入口约定见[服务与入口](Frontends.md)。`uses` 不能代替链接和编辑目标所要求的包声明。

布局中 `{"kind":"canvas","slot":"processor","height":180}` 给当前目标提供一个嵌入式编辑区域。可加 `"path":"/tracks/@/processor"` 改用指定 ref 的目标。提供编辑器的包声明 `target` 和同名 `slot`，可用 `embeddedOnly:true` 不占独立页面。跨包编辑器若仅用于嵌入，必须填 slot。slot 命名规则同包名。布局也可以直接写同包编辑器的完整 `editor` 标识，此时省略 slot 和 path。详见[布局](Interface.md)。

资源提供者与使用者都须能从本包或直接依赖取得格式定义。资源键遵循 `[A-Za-z0-9_-]{1,64}`。包内路径从 files/ 向下写，用正斜杠分段，禁止空段、`.`、`..` 和绝对路径。没有任何资源时也可安装合成工具。候选由宿主按格式查找，只有逻辑中实际选用的资源会随合成固定提供包。

格式包在 `formats.<格式名>.collections` 中为每个集合声明 `{title, description?, fields?, hierarchy?}`。`fields` 把公开字段名映射到标量 Schema，可用 `string`、`integer`、`number` 或 `boolean`。`hierarchy:true` 表示有父子关系。

生产者在 `publish` 里为格式声明的每个集合选择一种映射。集合名必须完全一致。

- 本地发布如 `"publish":{"tracks":{"path":"/tracks"}}`。`path` 指向顶层 `identity:true` 数组。`fields` 把公开字段名映射到行内同类型的原字段名。声明层级时，`parent` 必须写行内指向同一数组的 `local` 字段名，父子关系不得成环。不公开附加字段或层级时省略对应映射。
- 沿用来源如 `"publish":{"tracks":{"source":"/input"}}`。此项只能写 `source`，它必须是指向本合成顶层 `ref` 字段的绝对路径。该字段须声明 `required:true`，且 `format` 必须是与本合成 `projection` 相同的字符串。宿主沿引用读取同名集合的完整目录，保留键、名称、层级、公开字段和顺序。可以连续沿用多层，引用不得成环。

目录查询见[接口概览](Contract.md)和[投影约定](Projection.md)。分层格式见 [Layers](Layers.md)，分轨、处理器和曲线见 [Audio](Audio.md)。

projection 的数据可为任意无环值树，包括字节缓冲和带生命周期的资源。present 约定呈现类型。audio、av 必须严格符合对应的字段集合，不能附加其他键。value 是 JSON 对象或数组，bytes 是字节，image 是紧密 RGBA8 字节，audio 是 {pcm:交错 Float32 字节,channels:声道数,latency:算法时延帧数}，av 默认是 {image:图像字节,audio:音频对象}。当格式声明 present 为 av，并像 [ct.av](../deps/ct.media/plugin.json) 一样声明字符串字段 signal（枚举 both、audio、image，默认 both），返回 av 的入口只交付请求的键，详见[按需读取音画](Projection.md#按需读取音画)。图像左上原点、直通透明，宽高取 request。原生 image 或 av 的 request.region 声明 x、y、width、height 四个 integer 时，生产者可以返回整帧或指定区域的紧密 RGBA。外层 width 与 height 保持整幅尺寸，区域的零宽或零高表示延至相应画幅边界。见[视频区域](Video.md)。音频长度为 frames，速率为 rate。所有输出在生产者侧对齐到请求的内容时间，latency 表示需要的前瞻帧数，接收方不再次延后或提前读。具体规则见 Audio.md。任何包都可定义其他投影并单独提供播放器。标准格式由 ct.media 包定义 ct.image、ct.video（单次请求返回一帧）、ct.audio、ct.av。

仅 `ct_play` 的图像终端（含 `av` 的 `image`）也可交付 [Metal 纹理](Metal.md)，由宿主按需转换为相同的直通 RGBA8。合成原生 `image` 和 `av` 仍使用字节。

声明监听的编辑器收到 `request.signal == "audio"` 时，`ct_draw` 直接返回 `{pcm,channels,latency}`，即使声明了 `as:"av"` 也省去音画外层。投影和播放器仍遵循各自的交付约定。

仅 `ct_draw` 对含图像的结果可用对象 `{output,targets?,plot?}` 包裹终端值。`output` 放原终端值。其余两项至少给一项，分别为[图内目标](Automation.md#编辑器提供的图内目标)和[本次绘图区](Geometry.md)。`plot` 只含 `x,y,w,h,mapping` 及按映射要求提供的 `a,b`。前四项为原图像素中的有限数，允许小数，矩形须有正面积且完整落在原图内。`linear` 和 `log` 须给出左右端对应的两个有限且不同的值 `a,b`，可递减，`log` 还须都为正。`pick` 由编辑器解释坐标，省略 `a,b`。手势的 `event.plot` 只取按下所用观察里发布的值。没有发布则省略。绘图区不进入投影、采样参数或视图文档。

投影的全部采样条件由 `formats.<格式名>.request.fields` 声明。省略 request 时，`ct_render` 只收到空对象。时间型格式可声明 `"t":{"type":"number","default":0}`。原生 `present:"image"` 必须声明 width、height，`"audio"` 必须声明 rate、frames，`"av"` 必须声明这四项。其他格式按需声明。四个布局字段都用 integer，并在各字段声明正整数默认值。实际值不得超过 2,147,483,647，宽高乘积不得超过 536,870,911 像素。

外层观察和动作可带这四个布局字段中未声明的项。宿主只用其中播放器或编辑器输出需要的部分，其余忽略。监听的 `signal:"audio"` 由编辑器消费，仅目标支持按需读取 AV 时也传给投影。其他未声明的投影参数报错。转发给上游的 `read` 只保留接收格式声明的字段，再按接收方的 Schema 补默认值并校验。播放器和编辑器按各自的 `as` 补足输出所需的布局参数，详见[观察请求](Observation.md)。`scale` 和 `position` 是保留名，只在编辑器请求中表示界面倍率和当前视图的位置快照。手势保留按下时的位置，`preview` 只传投影的采样条件，详见[编辑器约定](Editor.md)。动作返回完整新逻辑对象，读写由宿主统一校验。ct_validate 可选。

## 按动作选择实现

例如格式包 `demo.api` 声明 `"formats":{"demo.stat":{"entry":"measure"}}`。实现包和调用方都在 `requires` 中直接列出 `demo.api`。同包声明的格式可直接使用。跨包只通过间接依赖取得格式时会报 `UndeclaredFormatDependency`。对未声明 `entry` 的格式使用 `implements` 或 `capability` 会报 `MissingCapabilityEntry`。

实现包声明 `"implements":{"demo.stat":{"args":{"type":"object","fields":{}}}}`。有参数时把它们写进 `fields`。实现可以使用普通值、对象、按位置排列的数组、`asset`、`resource` 和 `ref`。后两种字段的格式必须由实现包或其直接依赖定义。实现参数不能使用 `local`、`member` 和带身份键的数组。实现包使用平台位码，按格式约定导出 `CTV measure(CT *c, CTV request, CTV options)`。函数名须匹配 `[A-Za-z_][A-Za-z0-9_]*`。打包时用 `--lib` 提供格式包的目录或 CTI，以便核对导出符号及签名。单独执行 `--check` 只检查声明，缺少依赖时报告 `incomplete`。

调用方在动作中声明 `"capability":"demo.stat"`。动作 `args` 仍定义它自己的公共参数。宿主在根层加入 `provider`（实现包名）和 `options`（该实现的参数），与它们重名的根字段会报 `ReservedCapabilityField`。布局中的 `kind:"action"` 节点省略 `args`，让使用者通过表单选择实现。具体查询、提交和调用示例见[按动作选择实现](Capabilities.md)。

## 视图状态类型

例如 `demo.grid` 只提供一种范围。每个 `viewTypes` 条目都需要能从默认值创建。可用 number、integer、boolean、string、嵌套 object 和按位置排列的 array。引用合成、素材、资源或具体逻辑行的字段，以及带身份键的数组，不能放在这里。

```json
{"abi":49,"name":"demo.grid","title":"坐标范围",
 "viewTypes":{"range":{"type":"object","fields":{
   "first":{"type":"number"},"span":{"type":"number","min":1,"default":10}
 }}}}
```

引用它的编辑器所在包把 `demo.grid` 列入 `requires`。下面是该编辑器的声明片段。

```json
{"schema":{"type":"object","fields":{}},
 "bindings":{"visible":{"type":"demo.grid/range","instance":"main"}}}
```

类型标识固定写成 `提供包名/类型键`，即使提供者就是本包也写全名。类型键和实例名遵守包名规则。这里的 `visible` 是回调收到的视图字段，遵守字段名规则，不能与私有 `schema.fields` 重名。请勿在私有 Schema 再声明一份范围。

同一具名视图、同一导航层内，两个编辑器明确绑定同一类型和实例名才会共享值。把实例名改为 `overview` 就能单独观察概览。一个编辑器在本层对同一个实例只用一个字段，避免提交两份互相冲突的值。跨包核对用 `pack.py --check` 的 `--lib` 指定各提供包目录。缺包时报告待核对，已给出提供包但缺类型时报告绑定字段及类型全名。用 `mock.py` 测单次绘制或交互时也需提供依赖，此时可以用 `--view '{"visible":{"first":3,"span":12}}'` 直接给值。测试不同入口间的共享、取消和重新挂接请用[具名视图](Views.md)。

## 作者如何填写 Schema

根节点为 object，字段表用 fields。所有类型都可写 title、description、default。对象只接受已声明键，空对象逐字段补齐。字段名匹配 `[A-Za-z][A-Za-z0-9_]*`。包名、动作名、格式名和编辑器本地键匹配 `[A-Za-z][A-Za-z0-9_.-]{0,179}`。请检查 JSON 没有重复键。需要可读的标题时直接填写中文 title。

| type | 特有属性 | 省略值 |
|---|---|---|
| number、integer | min、max 为闭区间，可用 unit、neutral 和 display 声明单位、复位值与显示方式，见[数值字段示例](../Claude.md) | 0 |
| boolean | 无 | false |
| string | enum 为非空字符串选项数组，labels 给选项配标题。没有 enum 时可用 display，见下文 | 空串 |
| array | 必填 items，可填 minItems、maxItems、identity、label、summary | 空数组 |
| object | 必填 fields | 逐项补齐 |
| local | target 为本合成内对象列表，required 可选 | 空字符串表示未选择 |
| member | source、collection，可填 required | 空字符串表示未选择 |
| ref | 必填 format（单名或格式数组），可填 required 和 [locate](Location.md)（identity、origin、custom）。原样传递位置、明确使用空位置或调用插件。省略时只打开来源。 custom 定位读取的逻辑由宿主追踪。 | 0 表示未连接 |
| asset | 可填 required | 0 表示未连接 |
| resource | 必填 format（单个格式名），可填 required。值为 `包名/资源键`，声明在合成逻辑或动作参数中 | 空字符串表示未选择 |

### 让默认界面更好懂

这几项只影响人看到的样子，不改存储值，也不进入计算。

- **选项标题**　`"enum":["eq","width"],"labels":{"eq":"三段均衡","width":"立体声宽度"}`。作品、CUT、MCP 和脚本里仍是 `eq`。可以只给一部分选项配标题，键必须是 enum 里的值。以后改名只改标题。
- **颜色**　`"display":{"style":"color"}`。值是 `#RRGGBB` 或 `#RRGGBBAA`，界面会出现色板。拖动时预览，松手提交一次。是否接受透明度由插件的 `ct_validate` 决定，色板只在当前值带透明度时显示透明度滑条。
- **对数刻度**　`"display":{"scale":"log"}`，用于频率、时间常数这类跨好几个数量级的 number。滑杆和旋钮按比例走，拖一格是乘一个倍数，此时 `sensitivity` 是每个点的比例。需要大于零的 min 和有限的 max，否则报 `InvalidLogRange`。存储值仍是原单位。
- **多行文字**　`"display":{"lines":3}`，取 1 至 12。回车提交，Shift 加回车换行。
- **行摘要**　对象数组没有 `label` 时，用 `"summary":["t","db"]` 指定 1 至 4 个数字或文字字段，列表会显示「时间 1.500 s   增益 −3.0 dB」。省略时取前三个简单字段。

默认值也受约束。枚举不含空串时请给合法默认值。ref 和 asset 仅使用环境内的编号，范围为 1 至 9007199254740991。required 为 true 时需在创建或提交时提供有效编号。合成依赖由实际字段递归推导，从别的环境复制时才能重映射。插件名永远用名字，不占这套编号。观察请求需能从空对象按字段默认值完成初始化，不可包含 ref、asset、resource、local、member 或带身份键的数组。动作 args 与合成 values 分别校验，路径采用 JSON Pointer，如 /tracks/0/gain。

## 一次调用的所有权

C 接口以 Cutrans.h 中的顺序和类型为准。CTV 为借用的不透明值，NULL 表示不存在。禁止直接解引用、强转宿主对象、越过回调保存裸指针。字符串采用以零结尾的 UTF-8，二进制内容用 data 取指针和长度。key 取对象键，at 取数组元素。get、at、text、key、data 对缺失或错误类型返回 NULL，number 也可读取布尔，缺失为 0。先检查 kind，尤其不要将错误的 NULL 直接传给 strcmp 或 memcpy。

- 宿主自动记录读取依赖。取某个稳定键对应的行用 `c->byKey(rows,key)`，保存时用 `c->setByKey(c,rows,key,row)`。按位置取第一行用 `c->at(rows,0)`。后者在换序后可能需要重新计算。详见 [对象与并发](Objects.md)。
- ct_service 接收当前调用的输入值，c->request 中有 service 字段。返回值与输入只在本次调用内有效，详见[服务约定](Frontends.md)和[独立模拟](Mock.md#单独验证服务)。
- ct_render 接收已归一化的完整逻辑。读取上游用 read，读取素材用 asset。只能读取 schema 及本次动作 args 中声明的实际编号。依靠 request 随机取样，相同输入不能依赖上次调用次序。
- ct_play 只收到投影及请求。ct_draw 和 ct_interact 接收目标合成的逻辑和单独的视图。`c->editor` 仅在这两个入口给出 `编辑器包名/键`。交互可返回完整 values 或目标的同步动作 `action:{name,args}`，两者互斥。也可更新 view 和 gesture。ct_draw 与交互各自自动记录依赖。详见 [Editor.md](Editor.md)。
- 调用 `c->catalog` 或 `c->catalogQuery` 读取上游公开目录，无需请求像素和声音。查询本合成对象数组用 `c->selectKeys`。查询返回的键可用于后续按键读取，参与计算的行内值仍需纳入读取前提。详见[对象与事务](Objects.md)和[投影约定](Projection.md)。
- 输入对象不可变。用 clone 浅拷贝，沿修改路径逐层复制并 put 或 set，append 增加数组元素。put 的 NULL 值删除键。buffer 返回清零的字节值和可写指针，只在结果交付前写。状态 state 是可丢弃的实例缓存。修订变化、重开和后台快照都可能使它失效。
- ct_action 返回完整对象，保持未修改字段。store 返回待提交素材编号，把它放入 asset 字段。若本次 job.start 指定了 output，须用 outputWrite 写出文件并直接返回传入的 values，不能调用 store。整个动作失败时不发布任何内容。不要直接写盘、修改输入或在计算回调中操作窗口。长动作可声明 background 为 true，轮询 progress。取消时尽快返回。交互回复中的 action 不可指定后台动作。
- ct_validate 只验证逻辑，成功返回 NULL，失败返回 c->str(c,"具体原因")。不可依赖 request、state、附件、进度或读取上游。其他入口若失败请立即 return c->fail(c,"具体原因")。带 CT* 的回调失败会记录错误，本次结果被拒。读取、分配、符号和素材接口均须检查失败值。
- resource 创建外部资源，type 由格式作者约定，cost 为估算字节数。成功后宿主接管 handle。消费者按约定的 type 调用 handle，宿主在首次取用前调用一次可选 wait。最后释放时调用一次可选 release，包括从未取用的情况。禁止把设备指针写进 CUT。写入 state 的资源应独立持有全部依赖。执行器可在同一份只读快照的多个帧之间保留它，也可随时清空。详见[生命周期](Runtime.md)。
- 库函数通过 `CT *bound = NULL` 和 `c->symbol(c,"包名","函数名",&bound)` 取得后按原型调用，传入 bound。需要内联时用 link 并在源码声明同名 extern，带上下文的函数传入 `c->linked(c,"包名")`。详见[调用身份](Calls.md)。避免重名导出和全局可变状态。库函数由作者自行给出头文件与生命周期。不得在调用结束后保留函数指针。

## 打包与运行分界

pack.py 对声明按 UTF-8、键排序、紧凑 JSON 序列化。CTI 外层 JSON 的 manifest 是该文本字符串，bitcode 为 LLVM 位码的标准 Base64，sha256 是清单字节、一个零字节和位码原始字节串接后的 SHA-256 小写十六进制。纯声明包使用空位码。作者只要交付 pack.py 的输出。运行时按需编译，切换合成引用、修改值或调整效果器顺序不会改变代码依赖。不要随 CTI 分发开发机的编译缓存。

## 附带文件和数据包

插件要用现成的大文件或本机动态库时，把它们随包附带，用 `c->file(c,包名,路径)` 取得位置。不要自己去应用目录或用户目录里找。

```c
const char *path = c->file(c, NULL, "words/a.txt");
if (!path) return c->fail(c, "附带文件不完整，请重新安装这个插件");
```

- 要读取作者选中的[资源对象](Resources.md)，传入 `resource` 字段值，如 `c->file(c,"lab.voices/reed","")`。这时路径从资源对象开始解析。若导出的是目录，可以继续指定目录内的相对路径。
- 普通包名传 `NULL` 表示这个包自己，也可以是 `data` 或 `requires` 里写明的包，以及依赖的包写明的数据包。其他包名会报 `UndeclaredDependency`。公共库使用绑定后的当前调用上下文，`file` 和 `fileDigest` 里的 `NULL` 都指该库本身。动态调用和联合编译遵守同一规则。
- 路径相对于包的 `files` 文件夹，可以是文件，也可以是其中的文件夹，空字符串是 `files` 本身。没有安装时返回 `NULL`，由插件决定怎么说明。
- 返回的绝对路径只在这次调用里有效，不要存进合成。文件只读。

带附带文件的包交付为一个文件夹，用 `--files` 打包：

```sh
python3 -B pack.py 源码目录 输出/我的包 --files 要附带的目录
```

里面是 `.cti`、`files` 和收据 `package.json`。收据列出每个文件的大小和摘要。包的摘要由 `.cti` 内的 `sha256` 和各附带文件的摘要依次相连后再算一次得到，没有附带文件时就是 `.cti` 内的 `sha256`。`install` 接受单个 `.cti`，也接受这样的文件夹。模拟器从源码目录旁的 `files` 里取同名文件。

## 可选的 macOS 实现

使用系统框架的 C 包或 Objective-C 包需要 macOS SDK 头文件。打包器优先取 `SDKROOT` 指定的路径，省略时通过 `xcrun --sdk macosx --show-sdk-path` 查找。代码由 Zig 内置的 Clang 编译。把用到的框架逐一写进 `frameworks`，例如下面的示例使用 `Foundation` 和 `CoreFoundation`。普通 Zig 和 C11 插件无需这些框架。

可将编译单元改为 plugin.m 并引入 [Apple.h](../api/Apple.h)。每个包只能选一个编译单元。此时打包器启用 ARC、Blocks 和 Objective-C 异常清理。导出入口与 C 完全相同。CTApple(c,v) 通过回调把值树复制为 Foundation 值，CTBox(c,obj) 复制回来。仅支持字符串、数、布尔、字节、数组和字符串键字典。不要向外抛异常，不可直接强转 CTV。每个源文件里的 Objective-C 类使用全局唯一类名。大缓冲或 GPU 纹理请直接使用 data、buffer、resource 和 handle，避免辅助转换的复制。调用其他系统框架请在 frameworks 中声明。

```objective-c
#import "Apple.h"
CTV ct_render(CT *c, CTV values) {
    NSDictionary *v=CTApple(c,values);
    return CTBox(c,@{@"length":@([v[@"title"] length])});
}
```
