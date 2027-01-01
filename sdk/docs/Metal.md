# 0.46 Metal 纹理交付

0.46 · ABI 46

两个插件在同一台设备上计算时，下游可以直接拿到上游的纹理，并让 GPU 自己等到它写完。合成仍只提供清单里声明的那一种投影。像素格式、色域、透明度、坐标和取样范围由格式包约定。需要导入不同设备、像素格式或 CPU 内存时，显式转换或报告不支持。

在格式包中声明例如 `"formats":{"demo.surface":{"present":"opaque"}}`。生产者和消费者依赖这个格式包。播放器声明 `"player":{"for":"demo.surface","as":"image"}`。原生纹理本身不能直接当作终端的 RGBA8 字节。

使用 [Metal.h](../api/Metal.h) 时，业务入口放在 `plugin.zig`，Apple 接口放在 `platform/apple.m`。清单声明 `"frameworks":["Foundation","Metal"]`，`build.json` 写 `{"bridge":"platform/apple.m"}`。按[目标与分发约定](Platforms.md)给 `aarch64-macos` 打包。打包器为桥接文件启用 ARC，即由 Objective-C 编译器管理对象引用。编译机还需要系统 SDK 和匹配的 llvm-link。要在其他目标上交付图像，按[跨设备约定](Delivery.md)选择 CPU 路径。

## 生产与消费

```objective-c
#import "Metal.h"
// queue 在本实例持有，同一次采样中生产者和消费者可用不同队列。
CTMetalPass pass = CTMetalBegin(queue);
// 生产者从空白输出开始。下游每次读取输入都要用相同的 pass。
CTV frame = c->read(c, source, NULL);
if (!frame) return NULL;
id<MTLTexture> input = CTMetalInput(c, frame, &pass, MTLPixelFormatRGBA8Unorm);
if (!input) return NULL;
// 先校验尺寸与颜色语义，再用 pass.commands 将 input 处理到新纹理 output。
// 提交前结束全部 encoder。由 CTMetalPublish 提交，不再自行 commit。
return CTMetalPublish(c, &pass, output);
```

- 生产者直接调用 Begin、编码和 Publish。输出用独立、持久的二维纹理，按需要声明 shaderRead、shaderWrite 等用法。按实际底层分配报告开销，头文件使用 `allocatedSize`。只转交上游时直接返回原值，避免重复登记。不要覆盖输入、发布共享池中的可变别名或向 CUT 保存任何句柄。
- 每个消费者新建自己的 pass。CTMetalInput 通过 `deviceHandle` 校验类型并借用原生资源，检查同一设备和指定的像素格式，然后在编码器之间插入 [GPU 等待](https://developer.apple.com/documentation/metal/mtlcommandbuffer/encodewaitforevent%28_%3Avalue%3A%29)。调用成功不能推断像素已经就绪。不能保留 CT、CTV、上游资源地址或把借来的纹理交给调用范围外的后台任务。
- 传输标签为 `ct.metal.texture`，对象是不可变的 NSArray，依次存放纹理、独占的 MTLSharedEvent 和去重的祖先及本次 command buffer 数组。每个生产者在最后一道编码之后通知自己的事件值 1。失败时完成处理器也唤醒消费者，以免后续队列一直等。终端必须检查整条链中每个命令的状态，出错时不能显示结果。
- 默认 command buffer 强持有实际读取的纹理到执行结束。宿主按[交付协议](Delivery.md)持有资源。即便结果未被读取或请求已取消，释放函数也会等本包的命令与完成处理器退出，之后才允许卸载代码。不要在完成处理器里等待会话、主线程或下一次求值。

## 把就绪的纹理直接交给画布

播放器 `ct_play` 可以把同一张纹理交给图像终端。以下例子适用于投影恰好就是符合下述约定的 `CTMetalPublish` 返回值。若投影还有其他成员，先用 `get` 取出纹理。也可在播放器中自行编码最后一次颜色转换，将转换结果经 `CTMetalPublish` 发布后交给 `CTMetalDisplay`。

`plugin.zig` 导出播放器入口。

```zig
const ct = @import("cutrans");
extern fn showSurface(raw: *ct.CT, projection: ct.Value) ct.Value;

export fn ct_play(raw: *ct.CT, projection: ct.Value) ct.Value {
    return showSurface(raw, projection);
}
```

`platform/apple.m` 只处理平台对象。

```objective-c
#import "Metal.h"
CTV showSurface(CT *c, CTV projection) {
    @autoreleasepool {
        return CTMetalDisplay(c, projection);
    }
}
```

- 使用范围限于播放器的 `as:image` 或 `as:av` 中的 `image` 字段。合成声明 `present:image` 或 `present:av` 时仍按[投影约定](Spec.md)交付字节，依赖方照常调用 `data`。直接在插件间共享纹理时，按上节声明自己的格式。
- 使用系统默认设备上的二维 `RGBA8Unorm` 或 `BGRA8Unorm`，仅一个 mip 级别，允许着色器读取，宽高严格等于本次请求。左上原点，颜色值按显示 sRGB 编码。透明度可以全不透明，或先对颜色编码再乘以透明度。不要使用自动解码的 `_sRGB` 像素格式、整数纹理、线性 HDR 或直通透明度。需要保留完全透明像素的隐藏颜色或低透明度下的完整色阶时，播放器直接返回直通 RGBA8 字节。
- `CTMetalDisplay` 会等待并检查整条命令链，将同一纹理以 `ct.metal.display` 终端资源交给宿主。无需 `getBytes` 或提前分配 CPU 副本。交付后不得再写，或从自建资源池提前回收其底层存储。宿主可独立保留就绪纹理直至最后一个观察者释放。
- 桌面直接采样纹理。请求像素时宿主才读回并按需交换红蓝通道、还原直通透明度。每个颜色分量用 `min(255, (分量 × 255 + α / 2) / α)` 作整数运算，α 为零时颜色置零。只查帧描述或位置不需要这些操作。

## 插件自行读取 CPU 内容与错误

只有需要 CPU 内容时才用 `CTMetalFinish(c, frame, MTLPixelFormatRGBA8Unorm)`。它通过 `handle` 等待命令和回调结束，检查整条链并返回纹理或空。等待本身不复制像素。可从共享纹理用 getBytes 直接写入 c->buffer。私有纹理要先在 GPU 上复制到可读纹理或缓冲区，受管理资源还需要同步。涉及精度变化时由播放器按格式约定明确换算。不要悄悄把浮点 HDR 当作 RGBA8 解读。

设备不一致、像素格式不符、不能创建共享事件或任一命令失败时，辅助函数报告错误。若支持 CPU 路线，在创建 pass 之前用格式协议协商，不能在已经报错后拼接一份看似成功的结果。CPU 仅在需要像素或回收未完成的命令时[等待命令完成](https://developer.apple.com/documentation/metal/mtlcommandbuffer/waituntilcompleted%28%29)。勿把这种等待放在音频设备回调或 GUI 主线程。

## 按源矩形读回

使用 [frame.get](Frames.md) 的 `delivery.crop` 可限定 CPU 读取的原图矩形。第一次从尚无 CPU 副本的 Metal 纹理读取 2 × 1 像素，只取这两个源像素。已有可覆盖该区域的读回结果时可直接复用。同一帧不同编号共享底图，裁片的坐标仍相对于原图。先裁切再按 `maxWidth` 采样，若只指定 `maxWidth` 则源矩形仍是整图。描述、坐标反查和原尺寸直显均无需读回。读回缓存受预算限制，释放后再次读取可能需要重新传输。

`frame.stats(space).process` 的 `readbackPayloadBytes` 累计统计成功读取的源像素字节数，`readbackStagingBytes` 累计统计这些读取额外使用的临时 Metal 缓冲区长度，包含行对齐。两项均不代表硬件总线流量。`readbackBytes` 是当前 CPU 读回页占用，按系统页向上取整。验证时分别比较请求前后的计数，成功复用同一份数据时 `readbacks` 和两项累计字节数都不增加。
