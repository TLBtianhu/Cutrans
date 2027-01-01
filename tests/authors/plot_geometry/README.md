# 0.49 绘图区的复验

[测量窗](demo.geometry/plugin.zig) 用公开的 [Canvas.Plot](../../../sdk/docs/Geometry.md) 发布每帧实际绘图区。横向两侧留白随图宽变化，左侧还有 0.25 点、右侧还有 0.5 点的小数偏移。画面用橙线标出游标，读数用按下时的 `event.plot` 反查，松开时保留 `position` 的其他字段。线性轴和反向对数轴请求外尺。拾取模式隐藏外尺并登记一个可点的对象。

[标尺布局](demo.ruler/plugin.zig) 是独立的 GUI。它把标尺放在监看器上方，监看器的父容器另留间距。点击「独立标尺」让标尺按自己的宽度排布，再点「跟随画面」恢复共用横轴。两种布局中同一时间范围都由 `timeline` 实例提供。

从仓库根目录在托管任务中运行 [geometry.py](../../system/views/geometry.py)。以下 `d` 是含 SDK、签名应用和 Plugins 的当前发行目录。

```sh
python3 -B tools/dev_task.py run 任务名 -- python3 -B tests/system/views/geometry.py --release "$d"
```

报告在任务验收目录 `geometry/geometry42.json`。先核对以下三处。

1. `mcp` 给出三种映射的原图像素。裁片、缩略图和仅计数查询都应保留整幅几何。拾取模式不应带数轴端点。`editedView` 是退出程序后用文本把工具从拾取改成对数轴，再以另一画幅重开的结果。
2. `desktop` 给出两种宽度的三个场景。比较图内和原生尺的左右端点、中点、1/8 和 3/4 处，MCP 另读回每次实际提交的位置。反向对数轴从 256 递减到 1，中点应接近 16。同一插值位置的图内值和外尺值应相同。实际橙线中心与按外尺位置换算出的原图横坐标允许相差 1 个设备像素。
3. `layout` 中的 before、after、wider 均应满足标尺与画面的 `plot.x`、`plot.w` 相同。free 应保持取景、另用自己的绘图区。

此项使用签名桌面的 NanoUI 离屏窗口和自动输入。它核对桌面实际提交的帧和原图像素，未测实体鼠标或屏幕光学输出。另用 [雾港灯标](../../../examples/editor_packages/ruler/README.md) 复核整幅 840 点宽画面上横坐标 630 点处的旧偏差。
