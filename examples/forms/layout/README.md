# 升格拍摄场记 · blind.layout

开拍前填场镜号和条次，按摄影机设置选择拍摄帧率、实拍秒数和快门角度，再选剪辑时的回放帧率。需要在拍完后补打场记板时，打开“打尾板”。点“下一条”会把条次加一并关闭“打尾板”，保留其余设置。第 999 条后需手动更换场镜号并重设条次。插件只记录当前条。

界面用 `plugin.json` 的两组公共控件组合，逻辑与动作入口在 `plugin.c`。投影 `blind.layout.slate` 保留当前场记字段，并给出三项估算。假定素材每帧都按指定回放帧率播放一次。

- `frames` 为实拍秒数乘以拍摄帧率。
- `playbackSeconds` 为素材帧数除以回放帧率，单位为秒。
- `exposureMs` 为单帧曝光时间。先用 1000 毫秒除以拍摄帧率，得到每帧的时间。再乘以快门开启的比例（快门角度 ÷ 360°）。

在本目录用公开 SDK 验证。将 `SDK` 和 `OUT` 分别设为 SDK 目录和已有的临时输出目录的绝对路径。随构建 71 交付的打包器已在临时目录检查 Zig 版本。示例把测试输出与源码分开保管。

```sh
python3 -B "$SDK/mock.py" .
python3 -B "$SDK/mock.py" . --values '{"captureFps":"120","timelineFps":"30","seconds":5,"angle":90}'
python3 -B "$SDK/mock.py" . --values '{"tail":true}' --action nextTake --args '{}'
src="$PWD"
(cd "$OUT" && python3 -B "$SDK/pack.py" "$src" "$OUT/blind.layout.cti")
```

默认实拍 4 秒得到 240 帧，回放 10 秒，每帧曝光约 8.333 毫秒。第二组设置应得 600 帧、20 秒和约 2.083 毫秒。第三条命令独立执行，返回第 2 条，`tail` 为 `false`。控件排列、提交和撤销需在桌面验证。
