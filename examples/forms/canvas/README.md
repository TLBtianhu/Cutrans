# 高清取景器 · blind.canvas

在局部画布上拖动白点选焦点，滑杆控制 1 至 6 倍放大。山景是示意图，整幅映射到可用区域。编辑器 `blind.canvas/frame` 的 `guides` 开关只控制三分辅助线。

作品保存焦点 `x`、`y`（从左上角起，各占画布宽高的比例）和整数倍率 `zoom`。唯一投影 `blind.crop` 给出 1920×1080 原图中的裁切矩形，`left`、`top` 是左上角，`width`、`height` 是原尺寸除以倍率，单位均为像素。焦点先四舍五入到原图像素，裁切框靠边时停止移动，保留实际焦点以便继续放大。

## 用公开 SDK 试跑

把 `SDK` 设为公开 SDK 的绝对路径，从本目录执行。切换到临时目录可以把编译器产生的中间文件留在源码外。

```sh
src="$PWD"
cd "$CUTRANS_SCRATCH_DIR"
python3 -B "$SDK/pack.py" "$src" blind.canvas.cti
python3 -B "$SDK/mock.py" "$src" --draw --request '{"width":200,"height":100}'
python3 -B "$SDK/mock.py" "$src" --request '{"width":200,"height":100}' \
  --interact '[{"phase":"down","x":100,"y":50},{"phase":"drag","x":150,"y":25},{"phase":"up","x":150,"y":25}]'
python3 -B "$SDK/mock.py" "$src" --values '{"x":0.75,"y":0.25,"zoom":2}'
```

默认矩形为 `(480,270,960,540)`。这笔拖动得到 `(960,0,960,540)`，再将倍率改为 4 得 `(1200,135,480,270)`。把末尾的 up 事件替换为 `{"phase":"cancel"}` 应恢复初始值。

## 画外松手

构建 71 的初版 `mock.py` 会拒绝画外松手，报“事件 2 坐标越界或压力超过 1”。使用已修正的 SDK 时，沿用上面的 `src` 和临时目录，执行以下命令。

```sh
python3 -B "$SDK/mock.py" "$src" --request '{"width":200,"height":100}' \
  --interact '[{"phase":"down","x":100,"y":50},{"phase":"drag","x":150,"y":25},{"phase":"up","x":201,"y":75}]'
```

松手时横坐标 201 超出了 200 像素宽的画布。模拟器应沿用最后一个画内点 `(150,25)`，包括它的纵坐标。检查 `result.cancelled` 为 `false`，`result.values` 为 `{"x":0.75,"y":0.25,"zoom":2}`，其中 0.75 来自 150 ÷ 200，0.25 来自 25 ÷ 100。实际窗口行为另按 SDK 的 Gestures.md 验证。
