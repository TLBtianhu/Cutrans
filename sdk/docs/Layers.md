# 分层图像 ct.layers · ABI 49

画布向下游交付独立的图层。木偶可以先形变像素，最后一次合成显示图。只需要层名和稳定键的界面用 `c.catalog(id,"layers")`，不必请求像素。

[ct.layers](../deps/ct.layers/plugin.json) 定义格式，另提供可由 LLVM 联合优化的[混合函数](../deps/ct.layers/plugin.zig)。它没有合成或播放器。生产者、播放器和图像转换插件按需使用 [ct.Layers](../api/Layers.zig)。只引用格式时声明 `"requires":["ct.layers"]`。调用混合、裁切或样式解析等依赖库实现的函数时再加 `"link":["ct.layers"]`。例如，`ct.Layers.style` 解析图层时会调用库中的 `ct_layers_blend`。在 SDK 目录可运行 `python3 -B pack.py deps/ct.layers /你的输出目录/ct.layers.cti`。

## 选择哪些层

生产者在清单里写 `"projection":"ct.layers","publish":{"layers":{"path":"/layers"}}`。合成的 `layers` 是从底到顶的 `identity:true` 对象数组，`label` 为 `name`。当前格式的目录每项只有 `$id` 和 `name`。下文的可选分组信息随图层取样传递。引用者可以在自己的 schema.fields 里写下面两个字段。

```json
{
  "source":{"type":"ref","format":"ct.layers","title":"画布"},
  "layer":{"type":"member","source":"/source","collection":"layers","title":"目标图层"}
}
```

按来源编号和 `$id` 绑定，改名和换序后仍选中原层。多个层可同名。若允许多种上游格式，用 `c.format(id)` 判别，先检查返回值。目录和跨合成选择遵循[投影对象协议](Projection.md)。

### 只调整部分图层

若合成仍输出 `ct.layers`，并且完整沿用输入的键、名称和顺序，可以把目录指向必填的顶层来源。下面是清单片段。新建合成只需指定 `source`，空调整表表示沿用原图。

```json
{
  "requires":["ct.layers"],"projection":"ct.layers",
  "publish":{"layers":{"source":"/source"}},
  "schema":{"type":"object","fields":{
    "source":{"type":"ref","format":"ct.layers","required":true},
    "adjustments":{"type":"array","identity":true,"default":[],"items":{"type":"object","fields":{
      "layer":{"type":"member","source":"/source","collection":"layers","required":true},
      "x":{"type":"integer"},"y":{"type":"integer"},
      "opacity":{"type":"number","min":0,"max":1,"default":1}
    }}}
  }}
}
```

例如 `{"source":2,"adjustments":[{"layer":"eye","x":8,"y":-3,"opacity":0.7}]}` 表示把眼睛右移 8 像素、上移 3 像素，原不透明度乘 0.7。调整行有自己的 `$id`，`layer` 才是来源的图层键。多行指向同一层时，这个例子先将偏移相加、不透明度相乘，再取样一次。上游加层、改名、换序都会反映在目录里，无须同步复制一份图层表。若合成本身增删层、改名或换序，应使用自己的 `path` 目录。

目录只告诉下游能选择谁。下游仍向调整合成取样，由它按相同时间向直接来源请求。透传原层时可借用原行。平移时，从目标矩形减去偏移量，取与画布相交的源区域，画布外补透明。随层遮罩使用相同偏移，剪贴依赖层使用各自的偏移。只改不透明度也要检查剪贴链，例如底层变为全透明时，上面剪贴到它的颜色也会消失。请求样式时只读上游样式。

### 按键取样

请求保留通用时间和完整画布尺寸，按需传入 `layerKeys`、`styleOnly` 和 `region`。所有区域使用 [ct.Region](../api/media/Region.zig) 表达。

```json
{"t":0.5,"width":1920,"height":1080,"layerKeys":["eye"],"region":{"x":640,"y":180,"width":320,"height":160}}
```

- `layerKeys` 缺省或为 `[]` 时取全部层。非空时按键取集合，重复只算一次，不根据传入顺序重排。不认识的键、空字符串键报错。选中层仍保留自己的显隐和混合参数。
- `styleOnly:true` 只取该时刻的图层样式和裁剪关系。即使点名取原稿也不生成 `pixels` 和 `mask`。省略或为 false 才请求图像。
- `region` 是完整画布内的矩形。左上角为原点，向右向下为正，单位为整数像素，包含左、上边界，排除右、下边界。四项缺省均为 0。宽或高为 0 表示该方向延至画布边缘。省略区域即全图。负值、越界、起点在画布外或空区域报错。区域裁切不改变原画布的分辨率、笔触粗细和全局坐标。
- `clip:true` 用原顺序中紧邻下层自己的有效透明度裁剪。若该层也开了裁剪，就继续向下取。遇到隐藏层或不透明度为零的层时保留该行，停止向下取，因为这一行已确定全透明。只为裁剪返回的层带 `dependency:true`，不把它的颜色画进结果。依赖层也被点名时按自己的显隐和混合参数着色。首层若开裁剪，下面视为全透明。
- 单取一层表示在透明底上画这一层及其必要裁剪效果。相乘、滤色等混合只看本次实际画出的背景。要得到原作在某块区域的最终外观，请保留全部参与混合的层。

下文用 `const L = @import("cutrans").Layers;` 引入图层接口。引用者可显式指定上游请求。`L.request` 保留通用采样字段，第二个参数是字符串数组，传 null 取全部，第三个参数传 null 取全画布。需要原样透传同格式请求时可直接用 `c.read(id,null)`。

```zig
const ct = @import("cutrans");
const L = ct.Layers;

fn readEye(c: ct.Call, id: u64, key: ct.Value) ct.Value {
    const keys = c.array() orelse return null;
    const name = c.text(key) orelse return c.fail("请选择图层");
    if (name[0] == 0) return c.fail("请选择图层");
    c.append(keys, key);
    const area: ct.Region = .{ .x = 640, .y = 180, .width = 320, .height = 160 };
    const request = L.request(c, keys, area) orelse return null;
    return c.read(id, request);
}
```

## 只取样式

```json
{"t":0.5,"width":1920,"height":1080,"layerKeys":["eye"],"styleOnly":true}
```

如果只需知道眼睛在 0.5 秒是否显示、按什么方式混合以及依赖哪一层裁剪，用 `L.styleRequest(c,keys)` 生成上面的请求，照常调用 `c.read`。返回的投影含 `styleOnly:true`，保留同一时刻、同一选层下的行、顺序、显隐、混合参数和裁剪依赖。传入区域仍要合法，不能靠零尺寸或 1×1 像素代表样式。用 `L.styleOnly(c,value)` 检查请求或结果。只含样式的投影不能合成为图，`L.picture` 和 `L.tile` 会报错。点选若需要真实覆盖率，要用 `L.request` 请求指针处的像素，并考虑变形、遮罩和裁剪。

生产者先求出影响样式的动态状态，再用 `L.begin` 规划行。对每行先判断 `L.wantsPixels`，返回 false 就跳过图像读取、光栅化和遮罩生成。对只读取上游样式的合成，继续向上游请求样式即可。缓存需区分样式、原稿与图像区域。宿主按实际读取的公开字段、动态控制和引用复核结果。仅改笔画通常不影响样式。若样式来自像素分析，该分析输入也会影响结果。用 `observe` 的 `stats` 逐级检查取样。纯样式结果自身的缓冲字节数应为 0。

## 投影及生产顺序

顶层有 `width`、`height`、`region`、`layers`。前两项是完整画布宽高，`region` 写入已展开的实际矩形，`layers` 只含本次所需图层。各行依然从底到顶。生产者无须生成 `picture`，不传笔画、编辑锁、视图、合成引用或私有缓存。

| 行字段 | 含义 |
|---|---|
| `$id`, `name` | 与目录相同的键和显示名 |
| `pixels` | 区域内从左到右、从上到下紧排的直通 RGBA8 字节。每像素四字节，RGB 未乘透明度。请求像素时省略表示全透明 |
| `mask` | 可选的随层遮罩。区域内紧排的 A8 字节，每像素一个 0 到 255 的覆盖值，省略表示全覆盖 |
| `opacity`, `visible` | 不透明度为 0 到 1 的数，默认 1。显示开关为布尔，默认 true |
| `clip`, `dependency` | 布尔，默认 false。前者要求下层裁剪，后者表示本次只作为裁剪依赖 |
| `blend` | 混合模式，默认 `normal`。未知名称报错 |
| `parent` | 可选分组元数据，值为父行键或空串。只表示归属，父行可能不在本次子集中。生产者负责校验和应用组变换，默认混合器不做额外组运算 |

图层空间平移、旋转等已由生产者应用，所有层的区域原点相同。局部像素 `(i,j)` 对应完整画布像素 `(region.x+i,region.y+j)`。遮罩、裁剪和行不透明度都留到混合时再乘。

**如何读隐藏层的原稿**　请求像素时，非空 `layerKeys` 中明确点名的层，即便隐藏或不透明度为零，也交付原始像素和随层遮罩。该行合成时仍然透明，取原稿直接读 `pixels`。要在下游重新打开它的显示并应用裁剪，须一并点名所需的下层。默认取全栈或仅作依赖时，隐藏层和零不透明度层可省略像素，行仍保留。空白层始终可省略像素。生产者对规划后的行调用 `L.wantsPixels(c,request,style)` 判断是否需要取原始数据。

逻辑行已包含最终样式时，调用 `L.select(c,"/layers",rows,c.request())`，按键和相对顺序选行。可见层需要下方的裁剪来源时会回到完整顺序。若行来自插件临时生成的数据，用 `L.begin(c,rows,c.request())`。它只复制所需行的上述元数据并标记裁剪依赖，不复制像素和遮罩。随后遍历返回的 `layers`，用 `byKey` 在原数组找回同键的行，只为这些行读素材、生成区域数据并填写 `pixels` 和可选 `mask`。能按区域计算时，用 `ct.Region.parse(c, projection)` 读取矩形，直接生成对应字节。已有完整图像时可调用 `L.crop(c,projection,fullBytes,4)`，遮罩用 1，覆盖全幅时复用输入缓冲。

下面的生产者示例中，每层引用一张 ct.image，直接使用与该层相同的取样区域。上游可以按区域交付，也可以交付完整画面。`ct.Region.crop` 统一取出区域内的紧排数据。清单需写 `"requires":["ct.layers","ct.media"],"link":["ct.layers"]`。宿主会自动记录读取的顺序、样式和图像。裁剪需要前一层时，顺序也会影响内容。

```zig
const ct = @import("cutrans");
const L = ct.Layers;

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c: ct.Call = .{ .raw = raw };
    const rows = c.get(values, "layers");
    const p = L.select(c, "/layers", rows, c.request()) orelse return null;
    const layers = c.get(p, "layers");
    for (0..c.count(layers)) |i| {
        const item = c.at(layers, i);
        const key = c.text(c.get(item, "$id")) orelse return null;
        const row = c.byKey(rows, key) orelse return null;
        const style = L.style(c, item) orelse return c.fail("图层参数无效");
        if (!L.wantsPixels(c, c.request(), style)) continue;
        const id: u64 = @intFromFloat(c.number(row, "image"));
        if (id == 0) continue;
        const image = c.read(id, null) orelse return null;
        const pixels = ct.Region.crop(c, c.request(), image) orelse return null;
        c.put(item, "pixels", pixels);
    }
    return p;
}
```

## 形变后重组

播放器或图像转换合成调用 `L.picture(c,projection)` 得到与当前请求同宽高的 RGBA8，区域外全透明。只要区域缓冲用 `L.tile(c,projection)`。两个函数都按原顺序重算裁剪，检查画布尺寸、模式和缓冲长度，失败返回 null。需要播放器时在业务清单中声明 `"player":{"for":"ct.layers","as":"image"}`，实现 `ct_play` 并直接返回前者即可。

木偶应先确定逆向采样需要哪些源像素。移动后的眼睛可能来自目标区域之外，双线性插值还要读邻近点。无法准确求出边界时，向上游请求所需层的完整画布。按键找到原层，将像素和随层遮罩一起变形，先处理裁剪依赖，再按原顺序重算裁剪。改动底层后，依赖它的裁剪形状也会随之改变。若要返回新的分层投影，逐级 `clone` 结果、数组和改动的行，替换相应字节，保留键、依赖标记和混合参数。不要写入借来的缓冲。最后再裁切输出区域。

若只需一张平面图，可以逐层处理，复用形变缓冲。先分配清零的 RGBA8 输出 `dst` 和每像素一字节的 `previous`。令 `count` 为区域像素数。每层用 `L.style(c, item)` 和 `L.data(c, item, count)` 读取参数和已检查长度的借用切片，必要时替换为自己的形变结果，再调 `L.merge(dst, previous, planes, style)`。前两者返回可选值，`null` 表示格式有误。混合失败返回 `false`。输入和输出分开存放。只要有效透明度时，将样式的 `dependency` 设为 1，`dst` 可以传 `null`。

每个像素的有效 alpha 等于源 alpha 乘行不透明度、遮罩覆盖率与裁剪覆盖率，最后一次四舍五入到 0 至 255。遮罩覆盖率为 `mask/255`，裁剪覆盖率为 `previous/255`，无此项时用 1。隐藏层写 0。每层用自己的结果覆盖 `previous`。例如 A、B、C 三层的源 alpha 分别为 128、128、255，B 和 C 均开裁剪，只选 C 时，A、B 分别提供 128 和 64，最终只有 C 的颜色，alpha 为 64。

`normal` 使用整数直通透明度叠加，单像素调用 `L.over(dst,src,alpha)` 时最后一项已经是有效 alpha。其余模式在当前 RGB 数值空间内仅对两层重叠部分混色，透明底上保留源色。支持 `multiply`、`screen`、`overlay`、`darken`、`lighten`、`difference`、`exclusion`、`add`、`subtract`、`hardLight`、`softLight`。加法和减法限制在通道范围内，减法为底色减源色。用 `L.blend(name)` 将名称转为枚举。
