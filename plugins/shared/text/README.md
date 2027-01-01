# 在一行里安排文字和控件

[graphics.zig](platform/graphics.zig) 提供 `StatusRow` 和 `Line`。它们和插件一起编译。字幕编辑器通过 `@import("caption").graphics` 引入，使用 [Board](platform/Board.zig) 的编辑器也能直接取 `Board.Line`。

先取本帧画布扣除两侧留白后的宽度。同一个 720 点宽的窗口里，侧栏和检查器都展开时，字幕画面可能只分到 260 点。按两倍显示，整行只有 520 个设备像素，不能按窗口宽度给秒数和节拍各留一半。

## 按重要程度依次放置

`StatusRow` 的 `left`、`right` 是行的两端，`baseline` 是文字基线。在字幕位图上，这三个量和 `reserve` 的宽度都用设备像素。`unit` 只缩放字号和间距 `gap`，默认间距是 12 个单位。每次绘制都从当前可用区域重新创建这一行。

```zig
var row = g.StatusRow{
    .ctx = ctx, .left = 16, .right = w - 16, .baseline = y,
    .unit = unit, .font = "PingFangSC-Medium", .gap = 8,
};
row.place(.right, 11, ink.text, &.{ "吸附首句开始  ·  120 BPM  ·  4 等分", "吸附首句开始  ·  4 等分" });
if (row.reserve(.left, 48 * unit, 96 * unit)) |slot| {
    g.box(ctx, slot.x, y, slot.width, 2 * unit, ink.accent, 1);
}
row.place(.left, 11, ink.muted, &.{ "待复核 2 / 6 句", "待复核 2 句" });
```

调用顺序决定优先级，左右只决定从哪一端开始放。上例先放右侧节拍，再给左侧的条形控件留空间，最后尝试显示待复核句数。

- `place` 用实际字体测宽，按给定顺序选择第一个能完整显示的说法。数字和单位要放在一起。所有候选都放不下时整项省去，间距也不占用。
- `reserve(side, minimum, ideal)` 先争取理想宽度，空间不足时缩到剩余宽度。恰好达到最小宽度仍可放置。再少一点就返回 `null`，两端都不移动。最小宽度为负、理想宽度为零或小于最小宽度时同样跳过。绘制与命中都用返回的 `x` 和 `width`，折叠的控件不发布点击目标。
- `available()` 给出剩余宽度。若初始宽 100 像素，右侧先占 30 像素，间距 5、倍率 1.5，则左侧还可用 62.5 像素。最小 40、理想 80 的控件拿到 62.5 像素，最小 63 的控件会折叠。

自由文字可用 `Line.fit`，例如在字幕块中显示一句话的开头。它用 CoreText 排版并在有余量时加省略号。必须完整显示的数值用 `Line.choose` 或 `StatusRow.place`。直接取得 `Line` 时用 `defer line.deinit()` 释放它，`place` 已在内部释放。实际用例见[字幕校对](../../src/ct.subtitle.editor/timeline.zig)和[歌声选择](../../src/ct.singing.editor/roll.zig)。

## 复验

在仓库根运行，`TASK` 指向已登记的任务，`d` 指向同批冻结应用、SDK 和插件所在的发行目录。第一条命令验证[控件宽度与折叠](../../../tests/system/editing/status_row.zig)。第二条命令在[字幕校对测试](../../../tests/system/editing/cue_grid.py)中缩窗后重新读取画布，比较深浅主题截图的文字宽度，再按实际命中位置拖动并重开。

```sh
python3 -B tools/dev_task.py run "$TASK" -- zig test --dep graphics \
  -Mroot=tests/system/editing/status_row.zig --dep cutrans \
  -Mgraphics=plugins/shared/text/platform/graphics.zig "-Mcutrans=$d/SDK/api/Cutrans.zig"
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/editing/cue_grid.py --release "$d"
```
