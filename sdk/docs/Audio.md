# Cutrans 0.49 音频与关键帧

使用 Zig 时先看[取样、处理器和分轨示例](../api/audio/Zig.md)。两种语言共用以下时间和投影约定。

[ct.multitrack](../deps/ct.multitrack/plugin.json) 定义分轨投影，同时提供可联编的混合函数。[ct.processor](../deps/ct.processor/plugin.json) 只定义效果器投影。[ct.curve](../deps/ct.curve/plugin.json) 提供数值插值。三个包都不创建合成。作者在清单的 `requires` 中列出使用的包。调用混合或插值函数时再把相应的库列入 `link`，以便 LLVM 联合优化。`ct.processor` 无位码，不列入 `link`。以下示例都只依赖公开 SDK。

[按视图试听](Monitoring.md)与作品导出共用下面的采样时间约定。只在编辑时独听或静音，用编辑器的私有设置或多编辑器共用的 [bindings](Views.md)。要让导出或引用方听见修改，才用合成的逻辑参数。

## 统一取样和时延

`ct.audio`、`ct.av.audio`、分轨中的每条音轨和处理器输出共用一条规则。**交付的 PCM 已补偿算法时延**。以 `rate` 帧/秒采样，`t` 为请求起点秒数。令 `first = round(t × rate)`，半帧向远离零的方向舍入。返回第 `i` 帧对应作品时间 `(first + i) / rate` 秒，`i` 从 0 到 `frames - 1`。负起点有效。有限素材范围外补零，保留有效的混响尾音。整段、分块、倒序和重复读取同一时刻应得到一致的样本。

`latency` 是生产者为在这个时间点交付声音已经承担的算法时延，单位为当前采样率的帧。消费者可据此估计提前量。**混音按同帧相加，剪辑按素材时间读取，两者均不再按 latency 移动 PCM**。例如两轨时延分别为 0 和 128，在同一时刻发出的两个脉冲应落在同一帧，合计时延为 128。刻意的回声、错拍、素材内的静音属于内容，保留其听觉位置，不计入算法时延。

[PCM.h](../api/audio/PCM.h) 提供头文件内的通用函数，无需链接库。

- `ct_audio_window(c,c->request,&w)` 读取 `CTAudioWindow {first,frames,rate}`，统一检查舍入和范围。窗口为左闭右开，帧数和采样率在 1 到 INT32_MAX 之间，两个端点在 ±2⁵¹ 帧内，以保证转秒后可读回原帧。跨采样率先重采样并把时延换算到目标采样率，向上取整。
- `ct_audio_expand(w,H,L,&extended)` 向前多取 H 帧历史，向后多取 L 帧前瞻。用 `ct_audio_request(c,extended)` 创建只含 t、rate、frames 的新请求，再加接收方需要的格式字段。用 `ct_pcm_read(c,audio,extended,&v)` 取得只读 `CTPCM`。它依据调用者给出的采样窗口检查声道、时延、字节长度和有限数。缓冲未对齐时复制。时延范围 0 到 UINT32_MAX。读到错误的窗口时，仅靠字节长度无法检测起点和采样率，请把同一窗口传给请求与解析。
- 样本采用小端交错 Float32，索引为 `i × channels + ch`，左右声道依次为 0、1。允许超过 ±1 的有限电平，混合函数不削波。`ct_pcm_size(frames,channels)` 检查长度并返回字节数，0 表示错误。利用 `c->buffer` 分配的清零缓冲在交付前可写。用 `ct_audio_value` 包装成恰含 pcm、channels、latency 的对象，交付前仍须保证字节内容有效。
- 除返回具体数值的函数外，检查和计算函数返回 1 表示成功，0 表示失败。返回指针的函数失败时返回 NULL。失败时丢弃输出并立即报告具体错误。传入原始指针时需保证长度和对齐，输入、系数和目标不得重叠。宿主借用值、指针均不得越过当前调用。

## 分轨与重加

`ct.multitrack` 是 opaque 投影。同一份投影提供按键取样和全量取样。自建目录的生产者用 `publish` 将集合 tracks 映射到顶层 identity 数组。读取者可先用 `c->catalog(c,id,"tracks")` 得到按目录顺序的 `[{"$id":"vox","name":"人声"}]`，无需计算 PCM。多格式来源先用 `c->format(c,id)` 确认实际格式。在逻辑中用 `{"type":"member","source":"/source","collection":"tracks"}` 保存相应 ref 的选择，见[投影对象](Projection.md)。

请求的 `trackKeys` 是稳定键数组，省略或空数组表示全部。未知、空串、重复键报错。非空请求按**目录顺序**返回指定项。单取某轨与全量中的这一轨，PCM、布局和时延应相同。只算被请求的轨及其真正需要的路由、侧链和控制输入，未请求的依赖轨不随结果返回。宿主自动记录实际读取的成员、顺序和字段。

| 投影字段 | 约定 |
|---|---|
| tracks | 有序数组。每项为 `{$id,name,pcm,channels,layout,latency}`，键和名称与目录一致。PCM 及其声道数、时延遵守上节约定。 |
| layout | 每轨的有序声道布局。单声道用 mono，左右双声道用 stereo。其他布局用公开约定的非空名称，并说明通道顺序。 |
| latency | 本次返回各轨时延的最大值，空集合为 0。 |
| additive | 布尔值。true 表示各轨同一布局，已包含相应推子和声像，按单位增益相加得到这些轨的合计。false 表示独立输出，不能默认相加。 |

例如空间矩阵可能同时发布“人声”“人声加混响”“监听”。重加三组会重复计入人声。此时生产者总是设置 `additive=false`，让调用者选一组或明确指定路由。若总线有非线性处理且各分轨相加无法复现它，也不能声称分轨重加就是该总线。提供总线监听时可单独发布一个可选的总线对象，或者由独立转换合成产出 `ct.audio`。**所有选择都沿用生产者的重加约定**，单选独立组后也不变成 true。

[Multitrack.h](../api/audio/Multitrack.h) 中的 `ct_track_keys_valid` 对照目录校验键。生产者用 `ct_tracks_select` 取得按目录排列的键，用 `byKey` 读取相应行。`ct_track_value` 使用带 $id 与 name 的行和音频对象创建新行。逻辑的 label 若使用别的字段名，先构造与目录同形的行。`ct_multitrack_value` 校验行并计算时延。`ct_multitrack_valid` 可在读回时校验投影结构。接收者用 `ct_multitrack_read(c,source,w,keys)` 一次完成选择、读取和核对。传入空数组取全部，传入 NULL 算错误，避免请求对象分配失败时意外读取所有声音。它先用 catalogQuery 读取所选公开目录，再按时窗 w 取 PCM 并核对数量、键、名称、顺序和时延。取一轨时不必依赖其他轨的名称。只查看名单时直接读目录即可。

例如一条主唱用发送把声音送到混响组，同时由鼓组控制压缩器。单取混响组时，若鼓组改变了送入混响的声音，仍要计算鼓组，交付时只返回混响组。把压缩器旁通后，若没有其他路径依赖鼓组，就不取它。生产者按路由决定读哪些输入，格式包不规定调音算法。若轨道在窗口中间才开始，只请求相交的源区间，其余位置补零。先把起点和窗口各自舍入到采样帧，再相减，避免半帧附近出现一帧偏差。

可用 `observe(stats=True)` 检查每次请求的实际键与时间范围。对同一窗口分别取单轨、整组，按公开键核对 PCM 字节、布局和该轨时延，再看单轨调用链是否省掉了与结果无关的来源。额外验证静音、发送、侧链、旁通、跨起点和分块。目录查询不会触发投影渲染，详见[观察统计](Runtime.md#核对一次观察实际取了什么)。

### 在指定轨上插入效果

保持 `ct.multitrack` 格式、所有轨的键、名称和顺序时，可以沿用必填的顶层来源目录。下面是清单片段。

```json
{
  "requires":["ct.multitrack","ct.processor","ct.media"],"projection":"ct.multitrack",
  "publish":{"tracks":{"source":"/source"}},
  "schema":{"type":"object","fields":{
    "source":{"type":"ref","format":"ct.multitrack","required":true},
    "inserts":{"type":"array","identity":true,"default":[],"items":{"type":"object","fields":{
      "track":{"type":"member","source":"/source","collection":"tracks","required":true},
      "effect":{"type":"ref","format":"ct.processor","required":true},
      "bypass":{"type":"boolean"},"side":{"type":"ref","format":"ct.audio"}
    }}}
  }}
}
```

新建时只指定 `source` 即可。若 3 号合成提供分轨，4 号合成提供均衡器，`{"source":3,"inserts":[{"track":"vox","effect":4}]}` 只为人声添加一个槽位。槽位自身的 `$id` 用于重排，`track` 是来源轨的键。同一轨的多个槽位按行顺序串联。上游增删未绑定的轨、改名或换序都不需要改写这份表。

下游向插入效果的合成取样。它只为选中且未旁通的槽位读取[处理器](#任意作者的效果器)，按每条轨各自所需的历史和前瞻扩展输入窗口，侧链只读接入级所需的区间。其余选中轨直接借用原窗口的数据。按原顺序交付各轨，保留声道布局与来源的 `additive`，重新计算本次返回的最大时延。若人声原有 5 帧时延，插入 3 帧前瞻后，人声的时延为 8 帧。其他轨的样本位置不变，混合时仍按同帧相加。

### 自建分轨目录

下面的单声道分轨生产者给每条轨指定一个音频合成，两轨允许同名。用 `ct_tracks_select` 校验未知键和重复键，按选择结果逐行读取。拖动一条未选轨道经过人声和钢琴，只要人声和钢琴的相对顺序不变，它们的合计结果就可以复用。

```json
{
  "abi":49,"name":"example.stems","title":"单声道分轨",
  "requires":["ct.media","ct.multitrack"],
  "projection":"ct.multitrack","publish":{"tracks":{"path":"/tracks"}},
  "schema":{"type":"object","fields":{
    "tracks":{"type":"array","identity":true,"label":"name","items":{"type":"object","fields":{
      "name":{"type":"string"},"source":{"type":"ref","format":"ct.audio","required":true}
    }}}
  }}
}
```

```c
#include "audio/Multitrack.h"
CTV ct_render(CT *c, CTV values) {
    CTAudioWindow w;
    CTV rows=c->get(values,"tracks"), keys=c->get(c->request,"trackKeys");
    CTV ids=ct_tracks_select(c,"/tracks",rows,keys);
    if (!ids || !ct_audio_window(c,c->request,&w))
        return c->fail(c,"分轨请求无效");
    CTV request=ct_audio_request(c,w);
    if (!request) return c->fail(c,"无法创建音频请求");
    CTV tracks=c->array(c);
    if (!tracks) return c->fail(c,"无法创建分轨数组");
    for (size_t i=0;i<c->count(ids);++i) {
        CTV row=c->byKey(rows,c->text(c->at(ids,i)));
        uint64_t id=(uint64_t)c->number(c->get(row,"source"));
        CTV audio=c->read(c,id,request);
        if (!audio) return c->fail(c,"读取音轨失败");
        CTV track=ct_track_value(c,row,audio,"mono");
        if (!track) return c->fail(c,"无法建立音轨");
        c->append(c,tracks,track);
    }
    CTV result=ct_multitrack_value(c,tracks,w,1);
    return result ? result : c->fail(c,"需要有效的单声道音轨");
}
```

### 混合函数

调用以下函数时把 `ct.multitrack` 同时写入 requires 和 link。只读取某一轨时不必链接。两种原始混合函数都向已有缓冲叠加，第一轨开始前需清零。

- `ct_mix_add(dst,out,src,in,frames,gain,map)` 用线性增益 gain 叠加。map 为 NULL 时，同声道数按序相加，单声道转双声道复制到左右，双声道转单声道取平均。其他变换必须提供矩阵，调用者负责确认布局。map 是按行存放的 out × in 个 Float32，每一行对应一个输出声道。例如交换左右声道用 `{0,1,1,0}`。
- `ct_mix_aligned(dst,w,channels,src,gain,map)` 使用相同规则，只在目标窗口 w 和 CTPCM 来源窗口的交集叠加。无重叠时保持原样，采样率不同则失败。
- `ct_multitrack_mix(c,projection,w,channels)` 按目录顺序对可重加的返回轨做默认混合，得到 `ct.audio`。空集合输出静音。独立编组返回 NULL。要选一条独立轨时用 `byKey` 定位，验证后只把该行的 pcm、channels、latency 交给 `ct_audio_value`。播放器和转换合成都能使用这些函数。

## 任意作者的效果器

[Processor.h](../api/audio/Processor.h) 规定资源类型 `ct.processor`。生产者的 `ct_render` 直接返回这个资源。资源的首成员为 `CTProcessor`，其余参数由生产者自行定义。把参数复制到资源自有内存，回调只读并可重入。函数指针指向生产者**本包**中的代码，随资源保持有效。不要把 CT、CTV、借用字符串、缓冲、动态查询的 symbol 或其他包的资源句柄保存进去。禁止把资源写入作品。发布成功后由宿主最终调用一次 release。发布失败由生产者释放。若资源需要异步准备，可直接用 `c->resource` 带 wait，消费者仍以 `ct_processor_handle` 取得就绪句柄。

每个描述符针对一个采样率。处理器在同一采样率下必须能在扩展窗口求值，描述和参数不依赖本次窗口的起点或长度。自动化曲线需要复制完整的有效数据，在 process 中以绝对帧求值。一个槽位通过 ref 指向一个处理器合成，无需识别具体效果器名称或它的参数 Schema。旁通属于槽位，跳过读取、处理和时延，不改变上游处理器。

| 描述符字段 | 约定 |
|---|---|
| abi、size、rate | `CT_ABI_VERSION`、`sizeof(CTProcessor)`、当前采样率。 |
| channels | 支持的主输入声道数，0 表示任意。主输出保持声道数、顺序和布局。转布局请在处理链外显式映射。 |
| history、latency | H 帧历史、L 帧前瞻。输入首帧在目标首帧之前 H 帧，总长为 H + frames + L。输入的 `H+i` 是目标第 i 帧对应的原始时刻。 |
| sidechain、side_channels | 无侧链、可选、必需分别为 CT_SIDE_NONE、CT_SIDE_OPTIONAL、CT_SIDE_REQUIRED。侧链声道数 0 表示连接时接受任意声道数。无连接时 sidechain.samples 为 NULL。 |
| process | 接收只读描述和块，只写满目标输出。返回 1 成功，其他值失败。不得保留块或依赖上次调用顺序。 |

顺序播放时，长历史里几乎全部是上一块刚读过的内容。消费者可以用只含头文件的 [Recall.h](../api/audio/Recall.h)，`ct_recall(c,"键",window,ct_recall_audio,&id,&pcm)` 把上游窗口留在 `c->state`，只补读新的部分。状态随时可能被宿主丢掉，丢了就整段重读，结果相同。上游必须对任意切分给出相同的采样。

若算法内部产生 L 帧物理延后，可从扩展输入首帧开始运行内核，从其输出的 H + L 处截取 frames 帧交付。只需前瞻的算法可以直接读目标帧后的上下文。给出足够的历史，避免块首状态重置。无限历史算法要自行实现能随机访问的确定性求值，或明确采用有限支持的算法。处理器不能假设所有回调按播放顺序执行。

下面的最小效果器只调整线性增益。自定义参数和释放方式全部留在本包。

```json
{
  "abi":49,"name":"example.level","title":"增益",
  "requires":["ct.processor"],"projection":"ct.processor",
  "schema":{"type":"object","fields":{"gain":{"type":"number","default":1,"min":0,"max":8}}}
}
```

```c
#include "audio/Processor.h"
typedef struct { CTProcessor base; float gain; } Level;

static int apply_gain(const CTProcessor *p, const CTProcessorBlock *b) {
    const Level *level=(const Level *)p;
    size_t n=(size_t)b->window.frames*b->input.channels;
    for (size_t i=0;i<n;++i) b->output[i]=b->input.samples[i]*level->gain;
    return 1;
}

CTV ct_render(CT *c, CTV values) {
    CTAudioWindow w;
    if (!ct_audio_window(c,c->request,&w)) return c->fail(c,"采样请求无效");
    Level *p=malloc(sizeof(*p));
    if (!p) return c->fail(c,"无法分配处理器");
    p->base=(CTProcessor){.abi=CT_ABI_VERSION,.size=sizeof(CTProcessor),.rate=w.rate,.process=apply_gain};
    p->gain=(float)c->number(c->get(values,"gain"));
    CTV result=ct_processor_publish(c,&p->base,sizeof(*p),free);
    if (!result) {
        free(p);
        return c->fail(c,"无法发布增益处理器");
    }
    return result;
}
```

### 连接和处理

1. 通过 `ct_processor_read(c,id)` 读取未旁通的 ref，并检查返回指针。它通过 read 和带类型的 handle 借用描述符，只在这次回调有效。
2. 用 `ct_chain_plan(slots,count,target,&extended,stages)` 从末级往前计算窗口。主输入取 extended，包含整条链的历史和前瞻。stages 是长度为 count 的 CTAudioWindow 数组，每条侧链只取自己接入点的 stages[i]。它包含当前级和后续各级的历史和前瞻。旁通位置的 frames 为 0，跳过该位置。无需分级窗口时最后一个参数传 NULL。
3. 用 `ct_chain_process` 写入独立缓冲，或用 `ct_chain_audio` 直接交付音频对象。每经过一级，输入窗口左端裁 H 帧、右端裁 L 帧。该级侧链与该级输入取相同窗口。链逐级核对采样率、声道、窗口、时延和有限输出。最多借助两块临时工作缓冲。空链或全旁通原样传递。
4. 每级时延为 `max(当前主输入时延, 该级侧链时延) + 该级 L`，未连接侧链按 0。主输入时延 5 帧，第一级前瞻 3 帧，第二级侧链时延 15 帧、前瞻 1 帧，最终为 `max(5+3,15)+1 = 16` 帧。历史仅用来还原过去，不计入前瞻。

例如目标窗口为第 100 帧起的 10 帧，即 [100,110)。第一级需要 8 帧历史和 3 帧前瞻，第二级需要 2 帧历史和 1 帧前瞻。第二级的输入和侧链只取 [98,111)，第一级的输入和侧链取 [90,114)。若把整链的 [90,114) 直接交给第二级，窗口校验会失败。

以下接收者支持任意符合约定的处理器。改换效果器或调整槽位顺序只需编辑引用和行顺序。

```json
{
  "abi":49,"name":"example.rack","title":"效果链",
  "requires":["ct.media","ct.processor"],"projection":"ct.audio",
  "schema":{"type":"object","fields":{
    "source":{"type":"ref","format":"ct.audio","required":true},
    "slots":{"type":"array","identity":true,"maxItems":64,"items":{"type":"object","fields":{
      "effect":{"type":"ref","format":"ct.processor","required":true},
      "bypass":{"type":"boolean"},"side":{"type":"ref","format":"ct.audio"}
    }}}
  }}
}
```

```c
#include "audio/Processor.h"

static int read_signal(CT *c, CTV ref, CTV q, CTAudioWindow w, CTPCM *out) {
    CTV v=c->read(c,(uint64_t)c->number(ref),q);
    return v && ct_pcm_read(c,v,w,out);
}

CTV ct_render(CT *c, CTV values) {
    CTV rows=c->get(values,"slots");
    size_t n=c->count(rows);
    CTProcessorSlot slots[64]={0};
    for (size_t i=0;i<n;++i) {
        CTV row=c->at(rows,i);
        slots[i].bypass=(int)c->number(c->get(row,"bypass"));
        if (slots[i].bypass) continue;
        slots[i].processor=ct_processor_read(c,(uint64_t)c->number(c->get(row,"effect")));
        if (!slots[i].processor) return c->fail(c,"读取处理器失败");
    }
    CTAudioWindow target,w,stages[64];
    if (!ct_audio_window(c,c->request,&target) || !ct_chain_plan(slots,n,target,&w,stages))
        return c->fail(c,"处理器或采样窗口不匹配");
    CTV q=ct_audio_request(c,w);
    CTPCM input;
    if (!q || !read_signal(c,c->get(values,"source"),q,w,&input))
        return c->fail(c,"主输入窗口无效");
    for (size_t i=0;i<n;++i) {
        CTV side=c->get(c->at(rows,i),"side");
        if (slots[i].bypass || !c->number(side)) continue;
        CTV sq=ct_audio_request(c,stages[i]);
        if (!sq || !read_signal(c,side,sq,stages[i],&slots[i].sidechain))
            return c->fail(c,"侧链输入无效");
    }
    CTV result=ct_chain_audio(c,slots,n,target,input);
    return result ? result : c->fail(c,"请检查声道、侧链和各级处理结果");
}
```

## 数值曲线

[Curve.h](../api/audio/Curve.h) 只做数值计算，没有合成、音频格式或编辑器依赖。空间声场可以采样声源方位，动画可以采样横坐标。位置、角度和单位由调用者定义。角度跨过一圈时由调用者先展开数值。

`ct_curve_value(c,points,"x",seconds,base)` 只取一列数值。每行使用秒数 `t`，从左端点的 `ease` 决定过渡。允许行未排序，同一秒重复取最后一个有效点。缺少该字段或时间的点略过。没有有效点或目标时间无效返回 base。范围外保持端点。两端都有效时，令 `u` 为从左到右走过的时间比例，用下表权重在两端数值之间插值。

| ease | 权重 |
|---|---|
| linear、缺省或未知 | u |
| hold | 0，直到下一个点 |
| in | u² |
| out | u(2−u) |
| smooth | u²(3−2u) |
| smoother | u³(6u²−15u+10) |

例如 `[{"t":0,"x":10,"ease":"in"},{"t":2,"x":30}]` 在 1 秒时的 u 为 0.5，权重为 0.25，x 为 15。长曲线逐帧或逐样本求值时，可把数值复制成按时间严格递增、值有限的 `CTCurveKey` 数组，再用 `ct_curve_sample(points,count,seconds,base)` 二分查找。这样在处理器内求值也无需保留 CT 引用。
