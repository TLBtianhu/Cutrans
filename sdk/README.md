# 用 Zig 开发 Cutrans 0.49.0 插件

需要从多个插件中选择实现时，先读[选择实现](docs/Capabilities.md)、[语音合成](docs/Speech.md)和[函数声明](docs/Calls.md)。

构建 116 使用 ABI 49。ABI 规定应用和插件之间的函数签名、参数次序和类型。清单的 `abi` 必须是整数 49。联调时使用同一构建的应用、运行组件、SDK 和依赖包。接口范围见[公开约定](docs/Contract.md)，独立接入从[作者说明](Claude.md)开始。

只拿到 SDK 就可以编译和模拟插件。用 `plugin.json` 声明能力，`plugin.zig` 写算法和入口。只有声明、没有代码的格式包可以省略 `plugin.zig`。请保留完整 SDK，把你要修改的示例包单独复制到自己的工作区。

| 需要做的事 | 从 SDK 根目录找 |
| --- | --- |
| 写 Zig 插件、核对 C 类型 | [api/Cutrans.zig](api/Cutrans.zig)、[api/Cutrans.h](api/Cutrans.h)。声音、分层和媒体接口也在 `api/` 下 |
| 绑定公共库、切换实现 | [调用身份](docs/Calls.md)、[离线联调](docs/Mock.md)、[预热](docs/Preparation.md) |
| 让桌面与外部操作者按顺序交接 | [桌面脚本](docs/Automation.md)、[同步点](automation.py) |
| 减少重复初始化、按需借用与回收 | [运行实例](docs/Instances.md)和[设备与试听](docs/Monitoring.md) |
| 查声明和取值范围 | [docs/Spec.md](docs/Spec.md)、[protocol.py](protocol.py)、[validator/](validator/) |
| 打包、模拟、整理多平台产物、连接运行时 | [pack.py](pack.py)、[mock.py](mock.py)、[bundle.py](bundle.py)、[client.py](client.py)。打包器自动加载 `tools/` 中的辅助脚本 |
| 试运行或复核文档片段 | [example/](example/)、[tests/](tests/) |
| 在发行 SDK 中引用依赖包 | `deps/<包名>/` 由 [dependencies.json](dependencies.json) 指定。示例参数为 `--lib deps/ct.layers` |

| 可以直接改的 Zig 示例 | 先看什么 |
|---|---|
| [demo.scale](example/demo.scale/plugin.zig) | 一个能供多个平台共用的纯函数。打包选项在 [build.json](example/demo.scale/build.json) |
| [demo.dial](example/demo.dial/plugin.zig) | 合成取值、调用函数、播放器、动作和编辑手势。两种视图共用一份投影 |
| [demo.desk](example/demo.desk/plugin.zig) | 一个包同时提供根界面、属性布局和画布取景。根据窗口宽度组合公共控件 |

安装 Python 3.9 以上版本和 Zig 0.17.1。用 `zig version` 核对版本，或用环境变量 `ZIG` 指向可执行文件。打包器在临时目录检查内置 Clang 22.1.8，不会启动 Cutrans 或修改作品。请勿在存有 `a.o` 的目录直接执行 `zig cc --version`，该版本可能清空同名文件。

## 在本机模拟

在 SDK 根目录执行下面的命令。模拟器用 Zig 把刻度盘和依赖库的位码链接起来，调用 `ct_render`。默认位置为 0.25，百分比读数为 25。无需安装 Cutrans。[独立模拟说明](docs/Mock.md) 还给出了动作、越界拒绝、像素和拖动的验收方法。

```sh
python3 -B mock.py example/demo.dial --lib example/demo.scale --request '{"unit":"percent"}'
```

把 GUI 的输入宽度从 700 改为 900，再观察 `result.root.children[1]`。布局将从上下排列变为左右排列。这个离线结果可以检查组件声明，实际大小和点击要在桌面复核。

```sh
python3 -B mock.py example/demo.desk --service gui --input '{"width":700,"height":620,"id":1,"route":"edit","event":"","dark":false}'
python3 -B tests/test_author.py
```

[test_author.py](tests/test_author.py) 在临时目录打包三个示例，再从说明里提取 Zig 片段实测。它核对宽窄两种布局、视图时间、定位往返、深浅色画布的控制点和拖动取消，以及前端的一次本地收发。脚本使用 POSIX 套接字，可在 macOS 或 Linux 上运行。它不启动桌面，也不需要作者的作品或用户目录。

还可以按需要单独运行以下检查。协议检查只用 Python 标准库。交付和视图测试还会编译插件，所有临时文件随测试结束清理。

```sh
python3 -B protocol.py --check
python3 -B tests/test_protocol.py
python3 -B tests/test_delivery.py
python3 -B tests/test_instances.py
python3 -B tests/test_pool.py
python3 -B tests/test_view_types.py
```

[协议测试](tests/test_protocol.py)把接口与清单检查规则从 SDK 生成到空目录，再分别改动生成文件和源文件，核对检查命令能指出具体差异。交付测试比较 C 与 Zig 结果、取消和快照恢复。[实例测试](tests/test_instances.py)检查共享与独占借用、预热复用、素材和附件包摘要。[资源池测试](tests/test_pool.py)从公开说明提取两个独立包，核对共享存储、临时分配和预算不足时的结果。视图测试核对跨包绑定、独立概览、位置和监听声明。

## 打包交付

在 SDK 根目录执行。命令把安装包放入新的临时目录。接收端先安装库，再安装调用库的刻度盘。小工作台既能单独安装，也能在安装刻度盘后用它编辑。

```sh
out="$(mktemp -d)"
python3 -B pack.py example/demo.scale "$out/demo.scale.cti" --target portable64
python3 -B pack.py example/demo.dial "$out/demo.dial.cti" --lib example/demo.scale
python3 -B pack.py example/demo.desk "$out/demo.desk.cti"
```

LLVM 位码是交给运行组件的中间代码。默认按本机操作系统和处理器打包。`demo.scale` 的 `build.json` 指定了 `portable64`，所以上面第一条打包命令省略 `--target portable64` 也会得到相同的库。它只用参数和返回值，不导入宿主回调，不访问系统接口。允许的标量、缓冲区和运算见[公共位码约定](docs/Portable.md)。依赖平台功能的包、合成和服务继续分别打包。

例如已生成上面的 `demo.scale.cti`，给两个 Linux 目标交付时可以沿用这一份库。对其余两个包执行以下命令。

```sh
for target in aarch64-linux-gnu x86_64-linux-gnu; do
    python3 -B pack.py example/demo.dial "$out/$target/demo.dial.cti" --target "$target" --lib example/demo.scale
    python3 -B pack.py example/demo.desk "$out/$target/demo.desk.cti" --target "$target"
done
```

还可用 `aarch64-macos`、`x86_64-windows-msvc`，详见[目标与分发](docs/Platforms.md)。每份安装包只带本包的位码。打包时 `--lib` 可传包目录或已编译的 CTI，例如 `--lib "$out/demo.scale.cti"`。打包器校验依赖，交付时按包分别安装。模拟执行需要依赖的源码目录。跨目标编译成功后仍需在对应平台的运行组件中验证。若只想在作者目录里共享 Zig 源码，可在包的 `build.json` 中写 `{"modules":{"shared":"../common.zig"}}`，然后用 `@import("shared")`。公共源码随使用者编译，不单独安装。需要独立升级的函数库采用 `requires` 和 `link`。

## 按需要查阅

| 我想做什么 | 先看这里 |
|---|---|
| 组合根界面、换服务提供者、同时显示多个画面 | [工作区](docs/Workspace.md)、[独立入口](docs/Frontends.md)、[观察面](docs/Surfaces.md)、[具名视图](docs/Views.md) |
| 让多个窗口和 MCP 共用结果，在同一画布上切换需要的时刻 | [观察需求与计算](docs/Observation.md) |
| 从桌面已显示的画面取一块，或把缩略图上的点换回原图坐标 | [观察帧、交付和坐标](docs/Frames.md) |
| 在声音或物理模拟中跳到后段，从较近的有效状态继续算 | [可恢复的运算状态](docs/Checkpoints.md) |
| 已有异步队列，希望等待结果时其他编辑仍然可用 | [交付](docs/Delivery.md)和[协作调度](docs/Scheduling.md) |
| 只对当前视图静音或独听 | [试听与作品输出](docs/Monitoring.md)、[可运行的监听示例](docs/Editor.md#只让当前视图静音) |
| 在播放、拖动和跳转时保持正确的取样时间 | [预取策略](docs/Prefetch.md)和[取样测量](docs/Video.md) |
| 为编辑器绘制网格、标尺、曲线和控制点 | [公共画布](docs/Canvas.md)和[界面外观](docs/Appearance.md) |
| 让时间轴的绘制、缩放和拾取保持一致 | [时域映射与选择依赖](docs/Timeline.md) |
| 理解插件、合成、投影与编辑器的关系 | [公开接口](docs/Contract.md)、[清单和入口规范](docs/Spec.md) |
| 给一个已有合成写编辑器 | [布局与自动表单](docs/Interface.md)、[编辑器](docs/Editor.md)、[手势](docs/Gestures.md) |
| 查找某一层、某一轨，或从成片回到来源 | [分层](docs/Layers.md)、[分轨](docs/Audio.md)、[按需读取](docs/Projection.md)、[引用定位](docs/Location.md) |
| 找到同一对象并安全地修改 | [选择和事务](docs/Objects.md)、[计算和提交](docs/Execution.md) |
| 添加声库、模型或离线分析 | [资源](docs/Resources.md)、[后台任务](docs/Jobs.md) |
| 管理插件、作品和交接 | [来源与安装](docs/Repository.md)、[启停](docs/Availability.md)、[环境和空间](docs/Environments.md) |
| 在真实应用里验证 | [运行和播放](docs/Runtime.md)、[窗口脚本](docs/Automation.md)、[MCP 工具](docs/Tools.md) |
| 从独立软件接入调音内核 | [给 Claude 和独立作者的说明](Claude.md) |

## 连到桌面

**第一次连接**　可单独移动整个 `Cutrans 0.49.app`。桌面和 `Contents/MacOS/cutrans-headless` 均使用应用内的 LLVM 组件，无需设置 `CUTRANS_RUNTIME` 或安装开发工具链。只有在应用外单独运行裸程序时才需要指定库文件，例如在发行目录运行 `export CUTRANS_RUNTIME="$PWD/Cutrans 0.49.app/Contents/Resources/Runtime/libcutrans-llvm.dylib"`。库文件旁须有同名的 `.sha256` 文件。查询引用候选用 [candidates](docs/Objects.md#查询表单候选)，启动试听见[播放器选择](docs/Runtime.md#选择播放器)，桌面脚本见[窗口操作](docs/Automation.md)。

空配置下可直接用首页或 `run --isolated` 安装本地包。把 `CUTRANS` 设为应用中 `Contents/MacOS/cutrans-headless` 的绝对路径。用前文的 `out` 测试，以下命令只写新建的临时配置。

```sh
export CUTRANS_HOME="$(mktemp -d)"
python3 - "$out" <<'PYTHON' | "$CUTRANS" run --isolated
from pathlib import Path
import json, sys
for name in ("demo.scale", "demo.dial", "demo.desk"):
    file = Path(sys.argv[1], name + ".cti").resolve()
    print(json.dumps({"op":"install", "args":{"path":str(file)}}))
print(json.dumps({"op":"service.list", "args":{}}))
PYTHON
```

从同一终端启动桌面以沿用 `CUTRANS_HOME`，例如执行 `"$(dirname "$CUTRANS")/cutrans"`。在新空间创建刻度盘，切到「调节」查看监看器与属性面板。已有其他同名服务时，启动前用 `export CUTRANS_PROVIDERS='{"gui":"demo.desk","canvas":"demo.desk","schema":"demo.desk"}'` 选择示例。测试完成后退出该终端，避免其他工作沿用临时配置。

要验证外部编辑，按[独立服务与首次安装](docs/Frontends.md)另装 MCP 服务。按需安装[编码器](docs/Codecs.md)。可用下列脚本连接已经打开的桌面。传入应用包内的可执行文件绝对路径。桌面和脚本使用同一个 CUTRANS_HOME。其他观察者能看到已提交的改动，各自保留自己的选择、草稿和视角。

```python
import sys
from client import Client

with Client(sys.argv[1], mode="attach") as c:
    print(c.server["serverInfo"])
    print(c.call("env.list"))
    print([t["name"] for t in c.tools()])
```

只做自动测试时，使用 `Client(exe, home=独立目录, mode="isolated")`。默认 auto 先尝试附加，找不到桌面才创建独立会话。若附加后连接断开，客户端会报错。重新读取目标修订后再决定是否重试写入。

第一次联调慢插件时，等桌面写出 [targets 文件](docs/Automation.md#证明编辑发生在慢回调期间)，再让各位操作者分别附着。用 `env.list` 确认空间相同。图尚未算完时若输入改变，编辑器观察可能返回 `StaleInput`。此时应重新观察，确认新图中的对象后再操作。用 `demand="latest"` 时，旧等待还可能被新请求[取代](docs/Observation.md)。

## 从示例改自己的包

把示例包目录复制到自己的工作区，修改 `plugin.json` 的 `name`、`title` 及相关的依赖、编辑目标和格式名。一个包只有一个入口文件，其余源码从入口导入。

- [demo.scale](example/demo.scale/plugin.json) 只导出 `dial_scale(f64, f64) f64`。Zig 使用 `export fn` 按 C 调用约定导出，调用方用 `extern fn` 声明同一签名。
- [demo.dial 的清单](example/demo.dial/plugin.json) 在 `requires` 里声明直接依赖，又在 `link` 里列出需要一起编译的纯函数库。删掉库时也要一起改 `extern` 声明和调用。每个合成的 `schema` 定义作品字段，`projection` 指定唯一对外结果，`editors.main.schema` 单独保存视图设置。
- 新建刻度盘时位置 `amount` 默认为 0.25。动作 `set` 的 `value` 接受 0 到 1，含端点。传 1.5 应被拒绝。采样时把 `unit` 从 `fraction` 改为 `percent`，读取的 `reading` 就从 0.25 变为 25，原始 `fraction` 保持 0.25。
- 播放器只读投影。宽度为 200 像素时，默认前 50 列为青色。编辑器 `demo.dial/main` 通过 `preview` 取同一投影，默认在横坐标 100 画中线。关闭 `guides` 后编辑图和播放器逐像素相同。按下时将宽度保存在 `gesture`，拖动只预览，松手到横坐标 160 后位置变为 0.8，撤销一次回到 0.25。

## 调用和内存

普通平台包用 `const ct = @import("cutrans");`，在入口内通过 `const c = ct.Call{ .raw = raw };` 取得[便捷接口](api/Cutrans.zig)。`ct.abi_version` 表示接口版本，收到的 `*ct.CT` 是完整回调表。打包器按目标自动处理底层声明。

| 任务 | 入口 |
|---|---|
| 读字段、读数组、按键取行 | `c.get(values, "gain")`、`c.at(rows, i)`、`c.byKey(rows, key)` |
| 读取数值、文本、字节 | `c.number(values, "gain")`、`c.text(value)`、`c.data(value)` |
| 查询请求、上游投影、当前编辑目标的投影 | `c.request()`、`c.read(id, query)`、`c.preview()` |
| 构造返回值 | `c.object()`、`c.array()`、`c.put(obj, key, value)`、`c.append(rows, value)` |
| 选择是否保留顺读资源 | [`c.accessHint()`](docs/Prefetch.md) 返回 `.single`、`.sequence` 或 `.predicted`，同一请求的内容保持一致 |
| 窗口与专业编辑 | [`c.workspace()`](docs/Workspace.md)、[`ct.Canvas.init(c)`](docs/Canvas.md)、[`ct.Frontend.fromInput(c, input)`](docs/Frontends.md) |
| 取图取声 | [`ct.Region`](api/media/Region.zig)、[`ct.Signal`](api/media/Signal.zig)、[`ct.Layers`](api/Layers.zig)、[`ct.audio`](api/audio/root.zig) |

`ct.Value` 是可空的借用指针，只在本次调用期间有效。输入值只读，改动已有对象前先调用 `clone`。用 `put` 写入空指针会删除字段。写入数字可用 `putNumber`，分配失败时它会返回 `false`，此时立即返回 `null`。调用 `buffer` 取得已清零的可写切片和对应的返回值，只能在交付前写入。普通入口遇到业务错误时用 `return c.fail("原因");`，可选的 `ct_validate` 则以空值表示通过，错误时返回字符串值。

打包器会把 Zig 导出的函数别名还原成同名 LLVM 函数定义，供运行组件查找和链接。若提示缺少入口，先检查清单要求的函数是否标为 `export fn`，再按头文件核对参数和返回值。若提示包含作者路径，检查写入插件的绝对路径常量。交付只需 `.cti` 文件，无需把编译缓存、临时译本或本机动态库放进包里。

要复核底层接口时看 [Cutrans.h](api/Cutrans.h) 和 `ct.abi`。已有 C11 或 Objective-C 实现也能按[清单规范](docs/Spec.md)接入。使用 Apple 系统框架时另需 macOS SDK。C 与 Objective-C 入口自动包含当前 SDK 的 `Cutrans.h`。复制同名头文件到源码目录可能造成冲突。
