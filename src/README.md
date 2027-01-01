# Cutrans 源码地图

从 [build.zig](../build.zig) 看两个程序入口。[cutrans](desktop/main.zig) 建立 NanoUI 窗口，[cutrans-headless](host/main.zig) 处理无窗口命令。两者都使用 [Session](host/session.zig) 管理进程里的编辑空间。版本号在 [version.zig](host/version.zig)。

要改具体效果或编辑器，先查[插件索引](../docs/插件索引.md)。例如 [ct.edit](../plugins/src/ct.edit) 定义剪辑合成的输入和唯一投影，[ct.edit.editor](../plugins/src/ct.edit.editor) 提供主画面与时间轴。替换编辑器后，原来的合成仍能求值。独立开发只需要[公开 SDK](../sdk/README.md)。

## 从一个操作追到结果

| 遇到的问题 | 先看哪里 | 接着核对什么 |
| --- | --- | --- |
| 首页有包，工作区里却看不到 | [下载和收据](host/repository) → [可用性](host/registry/availability.zig) | [服务选择](host/registry/services.zig)和[模块加载](host/registry/modules.zig)用的是哪个空间、哪个已装版本 |
| 手指松开后改错了对象 | [指针事件与提交](host/editing/pointer.zig) → [本次手势](host/editing/gesture_state.zig) → [视图联动](host/editing/gestures.zig) | [读取记录](host/editing/reads.zig)和[合并](host/editing/merge.zig)能否区分按键取行与按位置取行 |
| 进入同一来源后时间或视角不对 | [引用定位](host/navigation/locate.zig) → [往返路径](host/navigation/navigation.zig) | 引用者映射出的位置、选中的[现场](host/views/scenes.zig)、[共享取景](host/views/bindings.zig)是否分别正确 |
| 参数已提交，画面还没变 | [求值](host/evaluation/evaluate.zig) → [投影缓存](host/evaluation/projection_cache.zig) → [帧交付](host/delivery/frames.zig) | 先查实际读取的值和请求，再查是否交付了旧帧。插件调用见[执行入口](host/execution/bridge.zig)及[回调表](host/execution/bridge/abi.zig) |
| 拖动界面时声音不连续 | [播放](host/playback/playback.zig) → [准备 PCM](host/playback/render_audio.zig) → [设备回调](host/platform/audio_macos.zig) | 对照[阻塞测试](../tests/system/playback/stall.py)里的真实回调记录，分别看缺帧和修改生效时间 |

要排查试听和导出不一致，先看[播放会话](host/playback/play_sessions.zig)有没有指定监听视图。指定后由[视图读取](host/views/monitor.zig)提供已提交的编辑设置，[取样器](host/playback/render_audio.zig)把该设置交给编辑器的纯音频路径。独立导出和下游合成始终读作品投影。编辑器约定见[试听与作品输出](../sdk/docs/Monitoring.md)。

## 保存作品与保存视图

- [环境](host/environment)保存合成、素材和包引用。[当前版本和撤销历史](host/environment/store.zig)持有[只读快照](host/environment/snapshot.zig)。桌面短时读取用 `Space.borrow()`，只在会话锁内且提交前有效。[后台写盘](host/environment/writer.zig)有独立的完成状态，确认已保存看 `env.status`。
- [视图](host/views)按空间、观察者、视图名识别。[现场文档](host/views/document.zig)保存工具、选择、位置和引用路径。[视图文件](host/views/book.zig)把多份现场放进 `entries`，用 `active` 指明当前现场。[保存队列](host/views/queue.zig)和[文件读写](host/views/files.zig)独立工作。
- CUT 和 VIEW 复用[文本编码与标识](host/documents.zig)。只改取景时，检查已绑定的 VIEW 是否更新、作品修订是否保持不变。重开找错视图时，对照[文档身份与恢复表](host/views/identity.zig)和[首页入口](desktop/home/start.zig)。文件位置见[模拟用户](../dev/README.md)。

## 桌面与控件

程序入口接收命令后，由[命令传输](host/frontends/transport.zig)按行读写 JSON、分派请求。这里负责协议收发，与桌面的[播放控件](desktop/workspace/transport.zig)职责独立。定位外部连接时从[进程挂接](host/frontends/attach.zig)进入。

[首页](desktop/home)管理磁盘环境、来源和已装包。[窗口](desktop/studio.zig)可以新建空白空间，也能挂接已有视图。工作区的组件树由 [GUI 插件](../plugins/src/ct.gui)提供，桌面负责[装配](desktop/workspace/render.zig)、[侧栏](desktop/workspace/outline.zig)、[监看](desktop/workspace/monitor.zig)和[播放控件](desktop/workspace/transport.zig)。通用[面板](ui/panel.zig)调用[自动表单](ui/automatic.zig)、[对象列表](ui/object_list.zig)和[字段绑定](ui/bindings.zig)。

标尺和点击位置不一致时，先查[谁在画尺](../sdk/docs/Editor.md#谁来画标尺)。对照同一帧的[原图绘图区](../sdk/docs/Geometry.md)、[桌面布局换算](desktop/workspace/geometry.zig)和[标尺](desktop/workspace/ruler.zig)。拖动沿用按下帧的映射。

## 构建边界

[宿主平台适配](host/platform)处理本机加载、声音设备和 Metal。[macOS 应用资源](platform/macos)用于装配应用。[LLVM 后端](llvm)由[单独的构建工具](../tools/build/build_runtime.py)编成运行组件。业务包、SDK 和作品都不参与空宿主编译。公开[校验器](../sdk/validator)与[宿主副本](host/validator)在冻结时逐文件核对。

[构建工具](../tools/README.md) · [测试入口](../tests/README.md) · [开发目录](../docs/开发目录.md)
