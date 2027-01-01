# 0.46 在同一张观察图上复看、裁切与点选

`observe` 取得图像后，`frame` 标识这次看见的图。它只在当前运行会话的这个编辑空间中有效，GUI 与附加的 MCP 客户端可共用。新开一个独立进程没有这份历史。画面变化后，旧编号仍指原来的图。要看最新内容，请重新观察。

## 取一个局部

```python
# c 已连接，s 为编辑空间，n 为合成编号。
r = c.call("observe", space=s, id=n, request=dict(t=2, width=1920, height=1080),
           delivery=dict(maxWidth=640))
if r["frame"] is not None:
    p = c.call("frame.point", space=s, frame=r["frame"], x=300, y=150)
    box = dict(x=p["x"]-64, y=p["y"]-64, width=128, height=128)
    eye = c.call("frame.get", space=s, frame=r["frame"], delivery=dict(crop=box))
    # eye["image"] 是局部 PNG 的 Base64，取图不再运行合成。
    if eye["frame"] is not None:
        c.call("frame.release", space=s, frame=eye["frame"])
```

- `request` 决定运算画幅、时间和区域等。生产者可能按 [region 约定](Video.md) 返回区域或完整画面。实际返回的整份 RGBA 是下文的原图，左上角坐标为 (0, 0)。编辑器的原图可以包含编辑标记。
- `delivery` 是顶层可选字段，只影响交付。可以加 `crop`，四个整数 `x,y,width,height` 必须齐全、宽高为正且完整落在原图内。再用正整数 `maxWidth` 等比缩小，宽度不会放大，高度四舍五入至少为一。省略两项时交付原图。每次 `frame.get` 都从同一原图重新取，可从缩略图恢复全尺寸。它不读取合成、音频或当前视图。
- `delivery.encoding` 可选 `png`（外部取图默认值，`image` 是 Base64 PNG）、`rgba`（`rgba` 是 Base64 的紧排、直通透明度 RGBA8，按行从上至下）、`file`（本机原始 RGBA8 文件）、`none`（只交付图像描述，不编码图）。选择 PNG 需要安装 [PNG 编码器](Codecs.md)。只需要画面时，对于支持分信号的音画投影另设 `request.signal="image"`。
- `encoding="file"` 时另传 `delivery.path`，指定现有目录内一个尚不存在的文件绝对路径，其他编码不接受此字段。文件为紧排 RGBA8，字节数等于交付宽 × 高 × 4，没有文件头。宿主写完后发布文件，不覆盖已有文件，返回 `path` 和 `bytes`（字节数）。客户端可直接读取或映射，文件由调用者管理，释放编号不会删除它。
- `sourceWidth,sourceHeight` 是原图宽高，`crop` 记录实际使用的原图矩形，`width,height` 是交付宽高。抽样取每个交付像素中心对应的原图像素。坐标从零起，`frame.point` 的 `x,y` 取自本次交付图内。响应 `x,y` 为被采样的原图整数坐标，不含窗口位置、屏幕倍率或裁片相对整幅的外部偏移。
- `frame` 与手势 `observation` 用途不同。对当前连接可交互的编辑图，可在 `frame.point` 结果里取原始 `observation` 与原图坐标，再用原来的 `observer,viewId` 调 [pointer](Gestures.md)。只读帧不会产生手势。跨连接读取不能接管别人的手势。过期手势须重新观察再按下。正在拖动时仍沿用按下的手势号。

## 读取这一帧的绘图区

当编辑器在 `ct_draw` 中发布了 [`plot`](Geometry.md)，`observe`、`frame.get`、`frame.targets` 和 `frame.point` 都返回同一个原图绘图区。桌面用 `frame.watch` 登记显示帧后，也可按其编号读取。只发 `plot` 而不发目标目录时仍能用 `frame.targets`。换页、只计数、裁片完全落在绘图区外，甚至后续已经换了工具，原图的 `plot` 都保持不变。没有声明时省略，不能从整张图的宽度猜有效区间。

```python
# 这一帧的横轴为线性，取缩略图中某一点对应的内容值。
p = c.call("frame.point", space=s, frame=r["frame"], x=300, y=150)
g = p.get("plot")
if g and g["mapping"] == "linear":
    u = (p["x"] - g["x"]) / g["w"]
    if 0 <= u < 1 and g["y"] <= p["y"] < g["y"] + g["h"]:
        print(g["a"] + u * (g["b"] - g["a"]))
```

这里 `u` 是从绘图区左边到落点的距离占宽度的比例。`p["x"]` 已经是交付时采样的原图整数位置，别再加一次裁框起点。精确拖动可以用原图上的小数坐标。对数轴按[几何约定](Geometry.md)换算。遇到 `pick`，用 `frame.point` 查该点候选，再用可交互观察的 `observation` 和原图坐标发 `pointer`。三维对象被遮挡时，由[编辑器的命中算法](Editor.md#交付绘图区与拾取)决定最终选择。查询候选本身不会触发手势。

## 寿命

在同一编辑空间调用 `frame.list(space)` 得到 `frames` 列表。核对 `desktop,observer,viewId,id,revision,request` 确定画面来源。格式定义了时间才读取 request.t。修订号相同也可能处于不同取景或草稿。取回时使用 `frame.get(space,frame,delivery?)`。每次交付有独立编号，共用未裁切原图。用完可 `frame.release(space,frame)` 提前归还一个编号。成功返回 `released=true`。保留、复看和释放都不修改 CUT。

本版每个运行会话有独立的 96 MiB 帧保留预算和编号数量上限。像素只为同一来源计费一次，仍在交付的引用也计入。分配受限、超预算或单帧太大时，直接交付仍可用，但 `frame` 为 `null`。帧可能被更新的观察驱逐。编号已释放、被驱逐或来自其他空间时返回 `InvalidFrame`，应重新观察。关闭编辑空间清除对应记录。

## 与桌面交换画面

附加连接中可用 `frame.watch(space,enabled=true)` 请求登记桌面实际显示的画布内容，按 `frame.list` 中的 `desktop=true` 找到相应编号。开启后等待桌面刷新。播放时 `request.t` 取显示帧的时刻，可能落后于正在走的播放游标。订阅按空间共享，用完以 `enabled=false` 停止后续登记。默认关闭。开关只改变保留要求，播放队列继续工作。

同一观察者与视图下，按 `surface` 区分同窗的[画面控件](Automation.md#定位画布)。例如 `image/before` 和 `image/after` 各自保留最近一次登记的图。每处更新后，原桌面帧号失效。需要留用时先用 `frame.get` 另存一个编号。历史编号不表明控件仍在窗口内，跨窗口时也不能只凭控件名判断来源。

`frame.list` 和 `frame.point` 中的 `encoding` 记录创建该编号时采用的交付方式。桌面直接持有原图，`desktop=true` 的记录始终为 `encoding="none"`。原图的 `backend` 表示其存放位置，`cpu` 为直通 RGBA8，`metal` 为[显示纹理](Metal.md)。列表和点选都不会编码或读回像素。对同一编号调用 `frame.get` 时独立选择交付方式。没有安装 PNG 编码器的情况下，也可以用 `delivery={"encoding":"rgba"}` 取回原始像素，或用 `delivery={"encoding":"none"}` 只保留一份新的编号。

`frame.show(space,frame,observer?)` 在指定观察者的预览区临时显示只读画面，包括它的裁框和缩放。省略 `observer` 取该空间首个已打开且显示预览的桌面窗口。省略 `frame` 关闭展示。结果包含 `observer` 和当前 `frame`（关闭时为 null）。没有对应桌面时返回 `NoDesktop`。桌面仍在拖动时，新的展示请求会返回 `ActiveGesture`，应先结束当前手势。这项显示不创建合成或手势。窗口独立持有显示所需的数据，释放原编号后仍能查看。

只读展示由已打开合成并显示 `monitor` 的窗口接收。[独立观察面](Surfaces.md) 可以发布画面给 `frame.watch`，不会被 `frame.show` 覆盖。可同时传入 observer 和 viewId 精确指定监看视图，响应含两项实际标识。点退出控件（目标 `id:stage/dismissFrame`）或按 Esc 可返回。也可以通过同一连接调用 `c.call("frame.show", space=s, observer="stage-1")`，这里的 `stage-1` 应换成展示时响应中的观察者。

## 观察内存

`frame.stats(space)` 检查空间有效性后，返回会话帧保留池的 `budgetBytes,chargedBytes,peakBytes,pixelBytes,metadataBytes,blocks,frames,borrows,evictions,rejected`。原图按实际分配计费，加上观察资料。编号删除后仍被借用的部分继续计费。`frame.list` 的 `sourceId` 可用来核对同时存活的帧是否共用原图，`backend` 为 cpu 或 metal。编号、来源和手势各有用途，不能互换。

`process` 统计进程内的共享图，包括 `blocks,rgbaBytes,displayBytes,textureBytes,readbackBytes,liveBytes,peakBytes`。显示转换和读回按实单列。同一分配只计一次，不能把会话预算再加一次。计数 `readbacks,readbackFailures,conversions,copiedBytes` 随进程累计，最后一项仅统计将借用来源复制到共享存储的字节。进程常驻内存还包括程序、插件、临时编码和其他分配。

GPU 纹理由播放器交给桌面时可直接采样。只拿描述、定位或在桌面展示整张原图无需取回 CPU 像素。第一次要求 CPU 像素时按整幅读回，包括只要小裁片的情况。同一来源的并发读取共享这份结果。进程另设 96 MiB 的读回缓存上限，`process.readbackBudgetBytes` 是可保留量，`cachedReadbackBytes` 是其中已用量，`readbackBytes` 还包括交付中临时使用的读回。放不下时仍可完成交付，最后一位 CPU 读者归还即释放，复看时可能再次读回。原图配额、读回缓存配额和正在使用的显示面分别计量。

## 按需查图内目标

编辑器可为一张观察图发布[目标矩形](Automation.md#编辑器提供的图内目标)。能保留原图时，保存的是完整目录。以下查询只影响这次回复，互相独立，不会改变取景、作品或手势。

- `observe` 和 `frame.get` 返回与本次交付裁框有面积交集的目标。每次 `frame.get` 的裁框都相对原图，省略时恢复全图。只想查目标可用 `delivery={"encoding":"none"}` 跳过编码。
- `frame.targets` 沿用该编号的裁框，不产生新帧号，不读取像素。适合从桌面帧或自己的观察图逐页查找。只改查询不必再取图。
- `frame.point` 输入交付图上的坐标，返回原图的整数 `x,y` 和包含该点的目标。比较时左上包含，右下不含。命中多个时按编辑器发布顺序列出候选。实际操作由编辑器解释，不能假定首项在最上层。要续读同一点，仍用 `frame.point` 和相同的交付图坐标。
- 四个入口都接受顶层 `targetQuery`。先按区域和可选的完整 `key`、`action` 精确过滤，再按发布顺序跳过 `offset` 项，取最多 `limit` 项。默认从 0 起取 64 项，最多 256 项。目标矩形始终是原图的完整矩形，不截短、不缩放。跨边缘的目标可能有一部分在裁框外。
- `fields` 是需要的列名列表，可选 `key action x y w h label unit value`，不能留空或重复。省略时取全部列。投影列的选择只改变回包，`key`、`action` 和矩形仍按原值匹配。未发布的可选列不会凭空出现。即使所取列全都缺失，匹配行仍占一项，内容为 `{}`。
- `targets` 是本页，默认返回精确匹配总数 `targetCount`。指定 `count=false` 可跳过总数，找到下一页的第一个匹配项就可停止搜索。指定 `limit=0` 只计数，返回空数组且无翻页提示，不能同时要求 `count=false` 或续读。没有发布目录的图不含这些结果字段。
- 若仍有下一页，`nextTargetOffset` 表示已读过的匹配数。保留成功的帧另给 `nextTargetCursor`。顺序翻页优先把后者原样传给 `targetQuery.cursor`，无需再次跳过前面的匹配项。用 `offset` 可从任意匹配序号开始，不能与 `cursor` 同传。
- `observe` 和 `frame.get` 创建帧号，不能传入 `cursor`。用回复里的同一 `frame` 执行 `frame.targets` 续读。点查则用同一点的 `frame.point` 续读。帧号、原图上的区域或落点、`key`、`action` 改变时须重新查询，误用返回 `InvalidTargetQuery`。字段、页长和是否计数可以中途更改。同一游标可重复读取。若 `frame` 是 null，本次结果仍有效，但不能复看。帧号失效后重新观察，不要拼接两张图的页。

```python
# r 是一次 observe 的回复。要查当前裁框内所有 drag 控件。
q = dict(action="drag", fields=["key", "x", "y"], count=False)
while True:
    page = c.call("frame.targets", space=s, frame=r["frame"], targetQuery=q)
    for target in page.get("targets", []):
        print(target["key"], target["x"], target["y"])
    if "nextTargetCursor" not in page:
        break
    q["cursor"] = page["nextTargetCursor"]
```
