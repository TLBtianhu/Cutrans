[先读 0.49 公开承诺](Contract.md)。集合的标量描述、分组、选择查询和跨包编辑器以该文档为准。

**ABI 49**　先看[投影交付与资源寿命](Delivery.md)。普通同步计算直接返回。后台计算可用 pending，私有设备格式见 [Metal](Metal.md)。缓存只影响复用，不能改变结果。

# Cutrans 0.49 · 投影对象、取样与依赖

一个合成只有一个投影。格式所有者声明可供选择的集合与取样请求。生产者公布目录并计算被请求的内容。引用者保存来源和对象键。宿主根据声明提供目录、选择、依赖校验与缓存。目录属于同一份投影的公开元数据，读取目录不需要调用渲染函数。

## 按需读取音画

图片和视频还可通过 `region` 指定取样矩形，`{"x":30,"y":8,"width":12,"height":6}` 与 ct.layers 使用同一组画幅内坐标。接收端按结果尺寸区分紧凑区域与整帧，详见[视频和图片的区域取样](Video.md)。

`ct.av` 的请求字段 `signal` 选择本次读取的内容。同一合成始终交付同一个格式。MCP 的 `transport` 仍为 `av`，未请求的部分连同它的附属字段一起省略。

| 请求 | 插件交付的全部键 | 时间含义 |
|---|---|---|
| `{"signal":"audio"}` | `audio` | 从 `round(t × rate)` 开始读 `frames` 个采样帧 |
| `{"signal":"image"}` | `image` | 在 `t` 秒读取一张 `width × height` 的 RGBA 图像 |
| `{"signal":"both"}` 或省略 `signal` | `image`、`audio` | 同一请求分别按以上时钟取样 |

这里的 `rate` 为采样率，单位 Hz。单取的字节、声道和时延必须与同一窗口合取时对应的部分一致。只取声音时不要解码画面或构造占位图，只取图像时不要生成静音缓冲。请求确实需要某一路、作品在该时段却没有内容时，才输出该路有效的透明画面或静音。

嵌套读取也要逐次选择。例如补帧插件透传声音时只需把原请求转给来源。补帧所用前后两帧只取 `image`，不能用它们的时刻重读或平移声音。剪辑变速后，若画面时刻对应的采样点与声音插值所需的第一个采样点不同，应分两次读取。向 `ct.image`、`ct.video` 和 `ct.audio` 发请求时不带 `signal`。

C 插件可用 [media/Signal.h](../api/media/Signal.h) 的 `ct_av_signal(c,c->request)` 读取位标志，分别与 `CT_AV_AUDIO`、`CT_AV_IMAGE` 按位与。向上游取样时可在新建请求上调用 `ct_av_select(c,request,CT_AV_AUDIO)`。完成后以 `ct_av_value(c,image,audio)` 封装结果，省略的一路传 `NULL`。要先检查所有请求过的分量都已成功生成。

只有源投影声明了音画呈现和对应的选择字段，宿主才解释这项请求。自定义结构的私有字段也可以叫 `signal`。即使它的编辑器或播放器最终显示为音画，宿主仍会把原字段交给插件，保留完整的显示结果。

## 公开集合

例如由包 lab.measure 定义格式。集合名是字段名。keys 是这个格式自定义的数组，请求中省略时代表全部，由生产者按约定解释。另见 [分层图像](Layers.md) 和 [音频处理](Audio.md)。
```json
{"abi":49,"name":"lab.measure","title":"测点格式","formats":{"lab.measure":{"present":"value","collections":{"stations":{"title":"测点"}},"request":{"type":"object","fields":{"keys":{"type":"array","items":{"type":"string"}}}}}}}
```
生产者在 publish 中按集合名声明目录的来源。自己维护稳定对象表时，用 path 指向本合成的顶层 identity 数组。格式属于别的包时，requires 必须直接列出它。本例中未声明额外字段，目录仅暴露有序的 $id 与 name，名称取数组的 label，未指定时显示键。组关系或信号语义由格式自己定义。临时检测结果先作为逻辑行采纳才能成为稳定绑定目标。
```json
{"abi":49,"name":"lab.instrument","title":"仪表","requires":["lab.measure"],"projection":"lab.measure","publish":{"stations":{"path":"/rows"}},"schema":{"type":"object","fields":{"rows":{"type":"array","identity":true,"label":"title","items":{"type":"object","fields":{"title":{"type":"string"},"level":{"type":"number"}}}}}}}
```

## 沿用来源的目录

例如校准器只调整测点读数，保留所有测点。让它沿用仪表的 `stations` 目录，作者增删、改名或移动测点后，下游就能看到同一份变更。校准器无需在自己的逻辑里维护另一张测点表。

```json
{"abi":49,"name":"lab.calibrate","title":"校准","requires":["lab.measure"],
 "projection":"lab.measure","publish":{"stations":{"source":"/input"}},
 "schema":{"type":"object","fields":{
   "input":{"type":"ref","required":true,"format":"lab.measure"},
   "offset":{"type":"number"}
 }}}
```

`source` 只能指向顶层的必填引用。这里的 `format` 必须与 `projection` 相同，写一个字符串。每个集合分别选择 `path` 或 `source`。写 `source` 时不得再指定 `path`、`parent` 或 `fields`。集合名、键、名称、层级、公开标量和顺序全部来自上游。需要改变这些信息时，请用自己的稳定数组发布该集合。

第二个校准器也可以引用第一个。查询目录时，宿主沿两层 `/input` 找到仪表，对同一份公开目录应用查询条件，全程无需调用 `ct_render`。下游仍只向直接引用的校准器取样。每一层自行处理请求和读数，按格式约定保留成员键。[位置映射](Location.md)也由引用者声明。若上例的 `input` 另行声明 `"locate":"identity"`，沿 `/input` 正查和反查时就会连同位置一起传递 `stations` 成员。

下游若选了 `north`，即使两台仪表都有同名同键的测点，换掉其中一层来源也会改变选择的含义。持久成员需同时清空或明确重绑，临时视图不能自动选中另一台仪表的 `north`。单纯重排原仪表的行不会改掉选中的键。

用 [mock.py](Mock.md) 测试时，给直接来源指定公开目录，例如 `--values '{"input":8}' --catalog '8={"stations":[{"$id":"north","name":"北站"}]}'`。若入口还会取样，另用 `--read` 提供投影。模拟器的 `catalog` 回包可用于检查保留的键和顺序。

## 选择与读取

```json
{"source":{"type":"ref","format":"lab.measure"},"station":{"type":"member","source":"/source","collection":"stations"}}
```

上例是 schema.fields 内的两个字段。member.source 可用 /source 表示合成顶层的 ref，也可以写 source 表示此对象内同级的 ref。编辑器和动作要访问合成的来源时使用 /source。member 的值是 $id 字符串，空字符串表示未选。可声明 required，编辑视图的选择须可清空。来源和集合共同限定身份。改来源时核对原选择，避免同名键被误用。删除持久引用的目标要同时重绑或清空。编辑视图里的失效选择可自动清除。目录本身不允许越过来源读取私有逻辑。

同一个 ref 的 format 可写一个格式名，或多个可接受格式名组成的非空无重复数组，例如 `{"type":"ref","format":["ct.image","ct.video","ct.audio","ct.av"]}`。值仍是一个合成编号。用 c->format(c,id) 判断命中格式。用 c->catalog(c,id,"stations") 枚举条目，结果是 [{"$id":"north","name":"北站"}] 这样的借用数组。它们与 c->read 相同，只可在能读上游的回调里对已声明的有效引用使用。不可在 ct_validate 里调用。目录不传 PCM 和像素。

消费者通过 c->read(c,id,request) 传入格式约定的键和取样窗口。按需处理选中项和实际依赖，要求完整结果时才执行全部运算。跨格式转发自定义字段前请确认意义相同。播放器只展示收到的结果。把结构合成为图片、音频供别的插件引用时，显式提供另一份合成。混合函数可按需 link，或在业务插件内用自己的算法。仅处理原始缓冲的纯函数包可同时定义格式。link 只允许含代码且无合成、无编辑器、无播放器的库，避免把整套界面联编。

## 成员身份在定位中的写法

同一个对象始终由来源、公开集合和稳定键共同确定。逻辑字段的 Schema 已指定 source 和 collection，值只写键。通用[定位请求与结果](Location.md#成员与依赖)由引用路径和方向确定来源，成员写作 `{"collection":"stations","key":"north"}`。不要把来源的私有逻辑路径写入定位结果或下游合成。同一来源的 stations 和 alarms 都有键 north 时，两者仍能独立选中。

## 可复用的计算

宿主自动记录每次计算实际读取的逻辑字段、选择条件、对象身份和上游请求。相同的上游结果即使从缓存取得，也保留它的依赖。直接把整行交给输出时，改变行中任意值都可能改变结果。按需计算时，只读需要的字段，记得包含前后过渡、控制信号和遮罩等真实输入。用状态加速时，清空状态后算出的结果也应一致。

例如 `rows` 是有稳定键的测点表。按键查找只依赖这个键是否存在，再读 `level` 才依赖其读数。若测点排序不影响结果，避免遍历整表查找。按位置取第一行则依赖当前位置的对象身份。

```c
CTV rows = c->get(values, "rows");
CTV north = c->byKey(rows, "north");
double level = north ? c->number(c->get(north, "level")) : 0;
```

编辑动作返回草稿时，可以用 `c->clone(c,rows)` 浅复制数组，在副本上调用 `c->setByKey(c,copy,"north",replacement)`。原样保留的其他行仍可与另一位作者的改动合并。

## 跨来源与合并

集合名使用字段名。集合描述使用非空 title，可补充 description。联合来源至少有一种格式提供指定集合。选到没有这个集合的格式时，选择留空。若把来源 A 换成 B，且两边恰好都有键 vocal，要沿用该键时在同一批 patch 中同时 replace 来源和成员。单看最终字符串相同无法证明用户确认过新对象。选择绑定看来源编号和键，不看显示名或行号。

读取逻辑里的 member 时，宿主连带核对其来源。动作参数或视图里的 member 用于选择时，通过逻辑中的对应 ref 读取来源。只枚举目录时不会渲染上游。

## 复用与实测

同一空间内，两个观察者可以复用同一份合成对相同请求交出的不可变结果。输入改变后，按旧请求实际读取的值、集合查询、来源、素材和包摘要逐项复核。关闭空间后，即使再次使用相同编号也要重新计算。切换视图不能共用游标、定位分支或正在拖动的草稿。

缓存不保存插件的可变状态或原生资源句柄。普通观察中，较大且耗时的图像可以使用临时文件映射，关闭最后一个引用即释放。播放线程使用单独的有界交付缓冲，音频设备回调只消费已经准备好的样本。插件要能在任何时刻从冷状态按请求计算，并且不得要求回调一定执行某个次数。

验证时按以下方式拆开测量。

- 使用 `observe` 的 `stats:true` 可以观察一次求值内部的调用树。它跳过跨请求结果缓存，仍允许本次计算内部复用和解码状态复用。
- 在启动进程时设置 `CUTRANS_PROJECTION_CACHE=0` 可关闭跨请求结果缓存。独立冷算基准请另开临时空间，保留相同的目标和请求参数。
- `CUTRANS_PROJECTION_STATS=1` 在空间释放最后一个计算实例时，把命中、写入、缓存分配峰值和临时映射次数写到标准错误。峰值只计算该结果缓存自己的内存，不包含进程、播放队列或映射的页。
- 视频的播放时钟预测、缓存对照和停留预取另见[视频](Video.md)。对照时要检查实际画面及时间。单凭命中次数不能推算屏幕刷新率。
