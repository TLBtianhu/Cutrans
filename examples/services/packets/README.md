# 月升时分 · 独立图片插件

两个 C11 包使用 Cutrans 0.46 公开 SDK，分别处理作品需要的素材和客户端需要的文件。

- `packets.qoi` 将 QOI 素材解码成 `ct.image`，需先安装 `ct.media`。用 `asset.import` 导入原件，再将素材号传给新合成的 `values.source`。像素从左上角开始，按目标像素中心映射到原图，最近邻取样，铺满指定的画幅。原图和交付图宽高比不同时会拉伸。
- `packets.png` 提供 `encode.png`，无其他包依赖。只装这一个 PNG 编码器即可给 MCP 交付图片。多个提供者共存时在运行进程启动前指定 `CUTRANS_PROVIDERS='{"encode.png":"packets.png"}'`。GUI 的预览和 MCP 的 `delivery.encoding="rgba"` 无需 PNG 编码器。

## 自行打包

使用 Python 3.9+、Zig 0.17.1 和构建 89 的 SDK。在独立工作目录内，令 `SDK`、`SRC` 和 `DEST` 分别指向公开 SDK、本例目录与要接收两个包的目录。项目仓库内请通过托管命令运行，临时包写入任务的临时目录。

```sh
python3 -B "$SDK/pack.py" "$SRC/packets.png" "$DEST/packets.png.cti"
python3 -B "$SDK/pack.py" "$SRC/packets.qoi" "$DEST/packets.qoi.cti" --lib "$SDK/deps/ct.media"
```

已有 MCP 连接 `c`，已安装这两个包及 `ct.media`、`ct.mcp` 时可以直接读取图片。

```python
import base64
from pathlib import Path

s = c.call("blank")["space"]
a = c.call("asset.import", space=s, path=str(Path("sample.qoi").resolve()))["id"]
n = c.call("create", space=s, plugin="packets.qoi", values={"source": a})["id"]
image = c.call("observe", space=s, id=n, request={"width": 640, "height": 360})
with Path("sample.png").open("xb") as out:
    out.write(base64.b64decode(image["image"], validate=True))
```

## 一次复验

`verify.py` 的唯一参数是包含 SDK、Plugins 和签名应用的发行目录。测试逐次新建临时用户和作品，使用 Python 标准库和 SDK 的 client.py。以仓库根目录和一个已注册的新任务为例，运行以下命令。

```sh
python3 -B tools/dev_task.py run 任务名 -- python3 -B examples/services/packets/verify.py "out/releases/Cutrans 0.46 · 构建 109"
```

1. 先只安装 GUI、MCP 和它们的声明依赖，再装媒体格式和解码器。生成一张含透明、半透明和不透明像素的 321×181 QOI 图片。测试涵盖六类 QOI 指令、跨行重复像素、截断、重复数过多、错误结束标记及过大画幅。
2. 不装编码服务时，检查原始像素、PNG 请求的缺失错误和桌面画布。随后只安装 `packets.png`，从真实 MCP 回复里读取 `image/png` 块，用独立的 Python PNG 解析和 zlib 解压，校验每一个像素和区块校验和。
3. 交叉检查六组尺寸。用原始数组计算期望值，比较整幅取样、`request.region` 局部取样、原帧的 `delivery.crop`，另将缩略 PNG 与缩略 RGBA 对照。64×255 和 5461×3 两组的扫描线加滤镜标志总量恰好等于一个 65535 字节的 DEFLATE 存储块。
4. 最后才安装官方 PNG 包并在同一帧上切换提供者。核对停用、启用、卸载、显式指定服务和作品导出的依赖。在无编码包、仅自研包、仅官方包三种情况下分别重开应用，通过 `frame.watch` 抓取桌面显示的原图并逐字节比较，同时比较三张完整窗口截图。窗口由 NanoUI 离屏启动，检查的是桌面渲染和挂接，未测试实体显示器。
5. 任务证据目录中 `report.json` 记录输入、输出、包和画面的摘要，`moon.png` 是自研编码服务通过 MCP 返回的原始文件，另有三张窗口截图。时间项记录一次首次取图和七次稳态取图的中位数，含 MCP 传输和 JSON 解析，不含客户端 Base64 解码。它们仅用于复验参考，无法据此拆分 LLVM 加载和纯编码开销。

## 适用范围

QOI 是顺序压缩的无损图像格式。解码器只分配请求区域的输出，仍扫描全文件以校验尾部，源图上限为四亿像素。色彩空间标记只做合法性检查，色值原样传递。PNG 编码器使用单个 IDAT 数据块和 DEFLATE 的无压缩模式，保留透明像素中的颜色，没有做压缩率优化。文件大小取决于画幅，在这张平涂插画上明显大于官方编码。两个示例只覆盖静态图片。
