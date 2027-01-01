# 0.49 · 用 Zig 画编辑图并拾取控制点

在 `plugin.zig` 里用 `const Canvas = @import("cutrans").Canvas;`。这个[画布组件](../api/Canvas.zig)提供网格、刻度、区间块、曲线、节点和选框。普通开关、数值栏和布局继续用[声明式控件](Interface.md)。桌面如何把图放进窗口由 [canvas 服务](Frontends.md)决定。这里处理的是图内的坐标。

## 一条能拖动的折线

在 SDK 目录旁新建 `desk.dial/`。把下面两段分别存为 `plugin.json` 和 `plugin.zig`。它给[刻度盘](../example/demo.dial/plugin.json)添加一个编辑器。拖动中间的点会改作品的 `amount`，开关网格只影响当前视图。

```json
{
  "abi": 49,
  "name": "desk.dial",
  "title": "折线刻度",
  "requires": ["demo.dial"],
  "editors": {
    "strip": {
      "target": "demo.dial",
      "title": "折线",
      "as": "image",
      "pointer": true,
      "schema": {
        "type": "object",
        "fields": {"guides": {"type": "boolean", "default": true, "title": "网格"}}
      }
    }
  }
}
```

```zig
const ct = @import("cutrans");
const Canvas = ct.Canvas;
const Value = ct.Value;

fn dial(w: f64, h: f64, amount: f64) Canvas.Point {
    return .{ .x = w * amount, .y = h * 0.55 };
}

export fn ct_draw(raw: *ct.CT, values: Value, view: Value) Value {
    const c = ct.Call{ .raw = raw };
    const b = Canvas.init(c) orelse return null;
    const points = [_]Canvas.Point{
        .{ .x = 0, .y = b.h * 0.8 },
        dial(b.w, b.h, c.number(values, "amount")),
        .{ .x = b.w, .y = b.h * 0.25 },
    };
    if (c.number(view, "guides") != 0) b.grid(b.bounds(), .{}, 32, 20);
    b.ruler(.{ .w = b.w, .h = 9 }, 0, 8, 4);
    b.note(.{ .x = 8, .y = 13, .w = b.w * 0.2, .h = 8 }, b.ink.accent, 0.9, false);
    b.curve(&points, b.ink.trace, 2);
    b.node(points[1], 6, true);
    const targets = b.targets(c) orelse return null;
    if (!targets.add(.{
        .key = "/amount",
        .action = "drag",
        .rect = .{ .x = points[1].x - 6, .y = points[1].y - 6, .w = 12, .h = 12 },
        .label = "位置",
        .value = c.get(values, "amount"),
    })) return null;
    return targets.output();
}

export fn ct_interact(raw: *ct.CT, values: Value, _: Value, event: Value, gesture: Value) Value {
    const c = ct.Call{ .raw = raw };
    const p = Canvas.point(c, event);
    const out = c.object() orelse return null;
    if (c.matches(event, "phase", "down")) {
        const w = c.number(event, "width") / c.scale();
        const h = c.number(event, "height") / c.scale();
        const center = dial(w, h, c.number(values, "amount"));
        if (Canvas.hitNode(p, center, 10)) {
            const g = c.object() orelse return null;
            if (!c.putNumber(g, "offset", p.x - center.x)) return null;
            if (!c.putNumber(g, "span", w)) return null;
            c.put(out, "gesture", g);
        }
    } else if (c.get(gesture, "offset") != null) {
        const amount = (p.x - c.number(gesture, "offset")) / c.number(gesture, "span");
        const copy = c.clone(values) orelse return null;
        if (!c.putNumber(copy, "amount", @max(0, @min(1, amount)))) return null;
        c.put(out, "values", copy);
    }
    return out;
}
```

在 SDK 根目录运行。第二条把外观换成深色。去掉 `--appearance dark` 就能对照浅色结果。

```sh
python3 -B pack.py ../desk.dial desk.dial.cti --lib example/demo.dial --lib example/demo.scale
python3 -B mock.py ../desk.dial --lib example/demo.dial --lib example/demo.scale \
  --draw --appearance dark --request '{"width":400,"height":200,"scale":2}'
python3 -B mock.py ../desk.dial --lib example/demo.dial --lib example/demo.scale \
  --request '{"width":400,"height":200,"scale":2}' \
  --interact '[{"phase":"down","x":104,"y":110},{"phase":"up","x":304,"y":110}]'
```

`b.width`、`b.height` 是像素数。每个界面点有 `b.k` 个像素，所以这张图对应 `b.w = 200`、`b.h = 100` 个逻辑点。绘制和拾取都从左上角算起。默认刻度 0.25，控制点在 (50, 55)。按下时 `Canvas.point` 把像素 (104, 110) 换成逻辑点 (52, 55)，比控制点靠右 2 点。用 [gesture](Gestures.md) 记住偏移和当时的画宽，松手时横坐标为 152 点，得到 `(152 − 2) / 200 = 0.75`。检查 `result.values.amount`。换成在空处按下或取消这笔，结果应该保留 0.25。

## 告诉其他人哪里可以拖

示例把控制点的几何也交给了[自动化工具](Automation.md#编辑器提供的图内目标)。查看 `--draw` 回复里的 `targets`。第一项 `key` 是 `/amount`，`action` 是 `drag`。两者合起来在同一帧内唯一。`rect` 和绘制一样用逻辑点，`add` 会自动换成原图像素。因此例子里 12 × 12 点的矩形会报告为 `x=88, y=98, w=24, h=24`，中心恰好是控制点的像素位置。切换主题不会挪动它。

部分出界的目标按画幅裁切，完全不可见的目标跳过。只登记可操作的区域，保证裁切后矩形的中心能命中对应动作。无效宽高、非有限坐标或分配失败时 `add` 返回 false。需要区分多个对象或多次引用时，`key` 应保留对象键和出现路径。可选的 `label` 和 `unit` 为非空字符串。`value` 用 `c.get` 取现有值，或用 `c.num`、`c.str`、`c.boolean` 创建当前显示的值。

不提供图内目标时，画完直接 `return b.image;`。自带后端或返回音画时，用 `targets.withOutput(result)` 传入完整结果。只请求声音时不返回图内目标。

## 画布和颜色

`Canvas.init(c)` 只在 `ct_draw` 调用，按请求分配一次 RGBA8 编辑图，带不透明的主题背景。分配失败返回 `null`。可以直接写 `b.pixels` 字节切片。内存归宿主，画布和切片只在这次调用里有效。作品投影和播放器独立用自己的色彩，不能读取编辑外观。

`b.ink` 给出[当前主题](Appearance.md)的 RGB 色值，使用 `0xRRGGBB`。常用的 `text`、`muted`、`line`、`major`、`accent`、`selected`、`trace` 分别是正文、次要文字、细线、主刻度、强调、选中和曲线。选中状态也要用轮廓等方式区分。作品图像和轨道自定义色保持原色。

自带绘制后端时，用 `Canvas.surface(c, brush)`。给 `Canvas.Brush` 同时提供 `rect` 和 `line` 两个回调，否则返回 `null`。回调接收逻辑点、RGB 和透明度。此时不分配画布像素，`b.pixels` 为空，`b.image` 为 `null`。由自己的后端绘制文字、交付最终图像、释放绘图上下文。

## 共用几何

矩形 `Canvas.Rect` 的 `x`、`y` 是左上角，`w`、`h` 是宽高。点 `Canvas.Point` 有 `x`、`y` 两个坐标。省略的字段默认 0。坐标、距离和尺寸用有限的逻辑点数，透明度用 0 到 1。网格和标尺不会绘制间距小于一个像素的刻度。

| 调用 | 用法 |
|---|---|
| `b.bounds()` | 整张图的逻辑点矩形 |
| `b.grid(r, origin, dx, dy)` | 在矩形 r 内按间距 dx、dy 画网格，origin 是任意交点 |
| `b.ruler(r, origin, step, major)` | 水平标尺，从横坐标 origin 开始，每 major 个间距画一次主刻度 |
| `b.tick(r, x, major)` | 在横坐标 x 处画一根竖线，major 为 true 时用主刻度色 |
| `b.tickAt(r, axis, value, .x, major)` | 用 axis 把数值换成横坐标，再画竖线。换成 `.y` 则沿纵轴定位画横线 |
| `Canvas.labelFit(&next, end, left, width, gap)` | 从左往右试放标签，next 初始为允许的左边界。放得下时返回 true 并更新 next，否则原位不动 |
| `b.panel(r, radius, rgb, opacity, border)` | 圆角矩形，border 为 0 时填充，大于 0 时按指定宽度描边 |
| `b.note(r, rgb, opacity, selected)` | 区间块，selected 为 true 时强调边缘。用 `Canvas.hitRect(p, r)` 判断是否命中，包含左边和上边 |
| `b.stroke(from, to, rgb, opacity, width)` | 画一条线段，`Canvas.segmentDistance(p, from, to)` 算到这条线段的距离 |
| `b.curve(points, rgb, width)` | 连接点切片。用 `Canvas.hitCurve(p, points, tolerance)` 找到容差内最近线段的起点序号 |
| `b.plot(x, step, y, base, rgb, width, shade)` | 从 x 起画等宽列，y 为 `[]const f32` 切片。每列宽 step，线宽 width，以透明度 shade 填充到基线 base。y 和 base 都从画布顶部算起。每像素一列时 step 用 `1 / b.k` |
| `b.node(p, radius, selected)` | 圆形控制点。用 `Canvas.hitNode(cursor, p, radius)` 判断命中，命中半径可比显示半径大 |
| `Canvas.hitNodes(cursor, points, radius)` | 返回半径内最近节点的序号。与 `hitCurve` 一样，等距时最后绘制者优先，未命中返回 `null` |
| `b.selection(r)` | 画半透明选框。要改变选中项，在交互回复的 `view` 里写入选择 |

## 用同一把尺画图和反查

`Canvas.Axis` 的 `a` 和 `b` 是数值范围，`start` 和 `end` 是画布坐标范围。两个范围都可反向。默认线性插值，频率轴可设 `logarithmic = true` 使用对数插值。下面把 20 至 20,000 Hz 横排，把 −24 至 +24 dB 从下到上排，画出 1,000 Hz、+6 dB 的控制点。

```zig
const hz = Canvas.Axis{ .a = 20, .b = 20000, .start = 0, .end = b.w, .logarithmic = true };
const gain = Canvas.Axis{ .a = -24, .b = 24, .start = b.h, .end = 0 };
const p = Canvas.Point{ .x = hz.map(1000), .y = gain.map(6) };
b.tickAt(b.bounds(), hz, 1000, .x, true);
b.node(p, 5, false);
```

交互时用同一组端点创建轴，`hz.unmap(Canvas.point(c, event).x)` 得到 Hz。映射不会裁剪，按字段范围约束最终值。给出有限、互异的端点，对数轴只接收正数。映射时数值范围为零或对数输入无效则回到 `start`。反查时坐标范围为零或对数端点无效则回到 `a`。

时间轴用 `Canvas.TimeRange` 表达[视图的可见范围](Timeline.md)。单位是秒。`fit(first, until)` 缩放到有效区间，`page(t)` 在游标离开页面后翻页，两者均返回新值。下例每页 4 秒，第 14 秒所在页从第 12 秒开始，游标落在正中。

```zig
const visible = Canvas.TimeRange{ .first = 0, .span = 4 };
const axis = visible.page(14).axis(b.bounds());
b.tickAt(b.bounds(), axis, 14, .x, true);
```

底层几何和颜色沿用 [Canvas.h](../api/Canvas.h) 和 [Timeline.h](../api/Timeline.h) 的公开实现。直接使用这些接口时，可从 `@import("cutrans").abi` 取到打包器为目标平台生成的绑定。

## ABI 参考

要在已有 C 工程里核对同一幅编辑图，可以使用下面的 `plugin.c` 和上面的 `plugin.json`。本段只返回图像，不附带自动化目标。每个包只保留一个编译入口。

```c
#include "Canvas.h"

static CTPoint dial(double w,double h,double amount) {
    CTPoint p={w*amount,h*.55};
    return p;
}

CTV ct_draw(CT *c,CTV values,CTV view) {
    CTCanvas b;
    if (!ct_canvas(c,&b)) return NULL;
    double t=c->number(c->get(values,"amount"));
    CTPoint v[]={{0,b.h*.8},dial(b.w,b.h,t),{b.w,b.h*.25}};
    CTRect plot={0,0,b.w,b.h};
    if (c->number(c->get(view,"guides")))
        ct_grid(&b,plot,(CTPoint){0,0},32,20);
    ct_ruler(&b,(CTRect){0,0,b.w,9},0,8,4);
    ct_note(&b,(CTRect){8,13,b.w*.2,8},b.ink.accent,.9,0);
    ct_curve(&b,v,3,b.ink.trace,2);
    ct_node(&b,v[1],6,1);
    return b.image;
}

CTV ct_interact(CT *c,CTV values,CTV view,CTV event,CTV gesture) {
    (void)view;
    double w=c->number(c->get(c->request,"width"))/ct_scale(c);
    double h=c->number(c->get(c->request,"height"))/ct_scale(c);
    CTPoint p=ct_point(c,event);
    CTV out=c->object(c);
    if (!out) return NULL;
    if (!strcmp(c->text(c->get(event,"phase")),"down")) {
        CTPoint center=dial(w,h,c->number(c->get(values,"amount")));
        if (ct_hit_node(p,center,10)) {
            CTV g=c->object(c);
            if (!g) return NULL;
            c->put(c,g,"offset",c->num(c,p.x-center.x));
            c->put(c,g,"span",c->num(c,w));
            c->put(c,out,"gesture",g);
        }
    } else {
        CTV offset=c->get(gesture,"offset");
        if (offset) {
            double t=(p.x-c->number(offset))/c->number(c->get(gesture,"span"));
            CTV copy=c->clone(c,values);
            if (!copy) return NULL;
            c->put(c,copy,"amount",c->num(c,fmax(0,fmin(1,t))));
            c->put(c,out,"values",copy);
        }
    }
    return out;
}
```
