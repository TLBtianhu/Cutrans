# 同屏助手

`mcp` 是独立的 MCP 入口包，只依赖 ABI 46。打包使用构建 109 发行版中的 SDK。服务名是 `mcp`，包名是 `sample.desk.mcp`。`probe` 是黑盒验收用的独立音画测试合成，入口不依赖它。

## 使用

在此目录，把 `SDK` 设成发行版 SDK 的绝对路径，`CUTRANS` 设成同批应用里的 `cutrans-headless`，`OUT` 设为输出目录。使用隔离的 `CUTRANS_HOME`。先在未打开空间时安装。

```sh
python3 -B "$SDK/pack.py" mcp "$OUT/sample.desk.mcp.cti"
python3 -B -c 'import json,sys; print(json.dumps({"op":"install","args":{"path":sys.argv[1]}}))' "$OUT/sample.desk.mcp.cti" | "$CUTRANS" run --isolated
export CUTRANS_PROVIDERS='{"mcp":"sample.desk.mcp"}'
"$CUTRANS" mcp --isolated
```

桌面共编时，在启动桌面进程前就要设置 `CUTRANS_PROVIDERS` 的 `mcp` 项。连接它时用 `mcp --attach`。接入方改自己的环境变量不会替换运行端的选择。PNG、WAV 交付和桌面分别需要编码器与 GUI 服务。

握手版本为 `2025-11-25`。初始化后发出 `notifications/initialized`，再用 `tools/list` 获取运行端的完整操作声明。普通编辑用 `tools/call`，传 `name` 和对象形式的 `arguments`。先查 `env.list`、`view.list`，按 `space`、`observer`、`viewId` 调用 `view.attach`。从返回值读取当前合成、时间和 `generation`。不同进程里的同名环境不保证是同一个空间。

额外的 JSON-RPC 请求有三种。

- `desk/describe` 给出快捷请求说明。
- `desk/seek` 只改当前共享视图的时间。参数为上述三项标识、读取的 `generation` 和秒数 `seconds`。若收到 `StaleView`，重新挂接读取当前视图后再决定是否移动。
- `desk/observe` 直接使用 `observe` 参数，返回与工具调用相同的文本和媒体块。当前视图的时间需要显式传给 `request.t`。点选必须使用本连接观察得到的 `observation`。

例如在 SDK 的 Client 上运行以下片段，前提是已选中了要共享的视图 `key`。

```python
v = c.call("view.attach", **key)
r = c.request("desk/seek", **key, generation=v["generation"], seconds=4.25)
if not r.get("isError"):
    v = c.call("view.attach", **key)
    blocks = c.request("desk/observe", **key, id=v["id"], request={"t": v["t"]})["content"]
```

## 验收

在已登记的开发任务中，运行 `python3 -B verify.py "$SDK"`。脚本使用 `CUTRANS_SCRATCH_DIR` 中的临时目录编译、安装、建环境和启动离屏桌面。只把摘要与最终窗口截图写入 `CUTRANS_PROOF_DIR`。测试需要发行版附带的应用和独立 Plugins 目录。

测试合成用同一参数控制两色条的分界点和零时刻单个脉冲样本的幅度。脚本比较解码后的浮点样本、同帧原始像素及 PNG、WAV 摘要。它还核对桌面实际展示帧的视图标识、时间和修订，验证视图移动不写作品，编辑提交才增加修订。

## 构建 87 实测与边界

只装上述替代入口时，SDK 客户端握手报告 `sample.desk.mcp`，列出 78 个工具。两条通知没有回包。畸形 JSON、错误 ID、未知请求和错误参数均收到对应错误码，之后仍能执行工具并响应 ping。

离屏窗口先用 CUT 将电平从 0.25 改到 0.5，游标移到 2.5 秒。MCP 找到同一具名视图，挂接数为 2。它把游标移动到 4.25 秒，旧版本的视图写入返回 `StaleView`。取消一次拖动后再拖动提交，电平变为 0.75。窗口登记的最后一帧和界面截图都显示 4.25 秒、修订 3。MCP 断开后重新连接成功。

关闭桌面后加入出厂入口，先选 `ct.mcp`、再选 `sample.desk.mcp` 分别重开。电平、修订、RGBA、PNG、WAV 摘要一致，导出包表只有 `sample.level`。两次重开各自使用新进程。跨进程保留的是作品，具名视图随原空间关闭而结束。此次未测同一运行进程中替换入口，也未测设备播放。

公开服务回调每次处理一个包。SDK 没有承诺按 MCP 连接保存插件状态，不能靠可能丢弃的缓存实现严格的握手顺序或会话订阅。公开的 `catalog` 直接返回宿主目录，快捷请求由 `desk/describe` 单独说明。转交操作后没有再处理结果的回调，所以快捷请求的结果沿用宿主的工具内容块。若要把“读取视图、按其时间观察并改写响应”合并为一次请求，需要补充受同一连接约束的操作调用接口或独立使用 `frontend` 协议。
