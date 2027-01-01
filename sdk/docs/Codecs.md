# 0.46 编码服务

投影在内存中保留原来的信号。图片使用 RGBA8 或按 [Metal 约定](Metal.md)交付的纹理，声音使用交错的 Float32 PCM。解码器把素材变成可计算的投影。编码器处理请求交付的那一份结果，不能改动源像素、编辑状态或作品。它没有合成、播放器或编辑器也可以单独安装。

## 选择与使用

- 用 [帧交付](Frames.md)的 `delivery.encoding="png"` 请求 PNG。省略编码时同样请求 PNG。先裁切和缩放，编码器只接收实际交付的尺寸与像素。
- `rgba`、`none` 和 `file` 分别交付原始像素、描述和原始像素文件，都不依赖 PNG 服务。桌面直接显示和设备监听不经过编码器。
- 向外部观察者交付音频时调用 WAV 服务。音画一起交付时两项服务各处理一份信号。仅需图片时可对支持按信号读取的投影使用 `request.signal="image"`。
- 安装提供 `encode.png` 或 `encode.wav` 的包。官方实现为独立安装的 `ct.png` 和 `ct.wav`。调用时才需要相应服务，缺少时编码明确失败。第三方实现可以独立替换。若有多个提供者，在运行进程启动前用 [CUTRANS_PROVIDERS](Availability.md) 指定包名，例如 `export CUTRANS_PROVIDERS='{"encode.png":"ct.png","encode.wav":"ct.wav"}'`。选择属于运行端，不随作品分发。

例如，复看时先取原始像素，再对同一帧调用 PNG 编码。两次传输都使用同一份原图。

```python
raw = c.call("observe", space=s, id=n, request={"width":640, "height":360},
             delivery={"encoding":"rgba"})
if raw["frame"] is not None:
    png = c.call("frame.get", space=s, frame=raw["frame"], delivery={"encoding":"png"})
```

## 开发一个编码器

```json
{"abi":46,"name":"demo.lossless","title":"独立无损编码","services":["encode.png"]}
```

导出 `CTV ct_service(CT *c, CTV input)`，用 `c->text(c->get(c->request,"service"))` 区分服务。以下是进程内的数据约定。

| 服务 | input 对象 | 返回 |
| --- | --- | --- |
| `encode.png` | 正整数 `width`、`height`，`rgba` 为 CT_BYTES。逐行自上而下，行内无填充，RGBA 各 8 位，直通透明度，长度为宽 × 高 × 4 | 完整 PNG 文件的 CT_BYTES，保留透明像素的 RGB |
| `encode.wav` | 正整数 `rate`、`channels`，整数 `frames`，`pcm` 为 CT_BYTES。小端 Float32，帧内按声道交错，长度为帧数 × 声道数 × 4，已按内容时间对齐 | 完整 IEEE 浮点 WAV 文件的 CT_BYTES，保留样本顺序和采样率 |

使用 `c->data` 只读借用输入，先核对尺寸、字节数以及乘法上限。使用 `c->buffer` 写入恰好所需的输出字节。失败返回 `c->fail(c,"原因")`。各次调用可并发，结束前需收回自己的工作线程。不能保存输入地址。宿主负责外部传输时的 Base64 和图片、音频字段。公开 JSON 工具 `service.call` 无法传递 CT_BYTES，请通过真实 `observe` 或 `frame.get` 测试。

验收时先确认没有编码器也能取得原始像素，再装包并用独立解码器逐字节核对透明图片和音频。分别记录首次加载、稳定编码和外部传输的耗时。换包后复看原帧应保持像素一致，编码后字节允许不同。
