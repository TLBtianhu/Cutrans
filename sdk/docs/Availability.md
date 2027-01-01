# 本机插件入口

桌面的「插件」页和 MCP 共用同一个开关。默认启用。停用后，作者无法再用这个包新建合成、打开其专用编辑器或选用其播放器。已经开始的试听可以继续，已存在的合成仍能渲染，仍可通过通用检查器和 CUT 修改。重新启用后可以重新打开专用界面。关闭入口会取消该入口正在进行的手势。

例如停用混音推子台后，混音合成里的轨道、电平和路由保持原样。切到另一个已启用的编辑器就能继续工作。停用混音合成包时，已有作品仍能使用其投影，其他插件仍能依赖它。停用带有 `exports` 的包时，选择器和 MCP 候选列表隐藏它提供的选项，已经选中的资源仍按原内容工作。只提供公共函数、格式或未公开附件的包由使用方按需加载，没有可关闭的独立入口。

只提供 `services` 的包也可以独立启停。停用当前 MCP 入口时，后续请求可以改用基础命令 `run --attach` 来恢复。

## 需要一个接口和指定一个包

在 0.49 的清单里，`requires` 填确切的包名，`uses` 填需要的服务名，`services` 填实现的服务名。比如一个编辑入口需要画布取景和自动表单，声明 `"uses":["canvas","schema"]`。第三方包声明 `"services":["canvas"]`，即可作为取景的候选。需要某个插件的函数、投影定义或编辑目标时，继续把那个包名列入 `requires`。满足某个服务不会代替具体包依赖。

在空用户中装好官方桌面后，安装另一家画布。假设新包名为 `example.canvas`，可在启动桌面和命令进程前这样指定它。

```sh
export CUTRANS_PROVIDERS='{"canvas":"example.canvas"}'
```

也可以停用默认画布，让运行时自动选择。确认新包是当前提供者，再卸载 `ct.ui.canvas`。只要还有满足需要的实现，`ct.gui` 应继续可用。若所有取景服务都不可用，依赖取景的入口会报告缺少的服务，仍可从首页或基础命令安装或启用一个实现。更换提供者不会改动作品的引用或存盘内容。

`CUTRANS_PROVIDERS` 是一个 JSON 对象。键为完整的服务名，值为确切包名，区分大小写，保留点、连字符和下划线。多个选择写在同一对象里，例如 `{"canvas":"example.canvas","encode.png":"ct.png"}`。未设置或传 `{}` 表示全部自动选择。空字符串、重复键、非对象和无效名称会报 `InvalidProviders`。设置只影响读取它的运行进程。附加连接采用所连接进程的选择。

### 在没有 MCP 时检查

将下列命令中的 `$CUTRANS` 换成已安装的可执行程序路径。已有桌面运行时，用 `--attach` 接入同一现场。

```sh
printf '%s\n' '{"op":"service.list","args":{"service":"canvas"}}' | "$CUTRANS" run --isolated
```

`service.list` 可省略 `service` 查询全部服务。结果中 `services` 只列可用的 `{service,name}`，`providers` 还包含不可用或停用的声明。每项以 `service` 和包名 `name` 标识，另有以下字段。

| 字段 | 如何判断 |
| --- | --- |
| enabled | 作者允许启用这个入口 |
| available | 开关已开，必要的包和服务均可解析，实际运行时仍可能编译失败 |
| selected | 未指定提供包时，当前进程会自动选用它 |
| error、detail | 不可用的原因和相关依赖路径，没有错误时为 null |

`service.call` 指定的 `name` 优先于进程设置。未指定时先查 `CUTRANS_PROVIDERS` 中对应的服务。没有显式选择时，在可用实现中按包名的字节顺序取第一个。显式选择不可用时不会悄悄改用别的包。查看 GUI 是否能用时，也要查询 `service="gui"`，因为它可能依赖多个服务。

看到 `MissingDependency` 时，沿着 `detail` 找缺少的具体包。看到 `MissingService` 时，核对需要的服务、显式选择和可用提供者。看到 `PluginDisabled` 时，检查对应入口开关。`ServiceDependencyCycle` 表示正在解析的服务相互依赖，检查哪一项可以改用独立提供者。

## 用 MCP 控制

```python
for package in c.call("library")["packages"]:
    if package["hasEntry"]:
        print(package["name"], package["release"], package["enabled"], package["environments"])

c.call("plugin.set", plugin="demo.dial", enabled=False)
c.call("plugin.set", plugin="demo.dial", enabled=True)
```

- `plugin.set` 返回 `plugin` 和 `enabled`。找不到包会得到 `MissingPackage`，包没有独立入口会得到 `NoPluginEntry`。使用已停用的入口会得到 `PluginDisabled`。
- `plugins` 与 `discover` 仍可查询已停用包的原声明。`library` 列出各版本是否启用、哪些环境用到了它。`editors` 仅列出当前可选的编辑器。
- `hasEntry` 表示同名包至少一个版本提供新建、编辑器、播放器、服务或资源选项。`enabled` 记录作者对该包名的选择。即使启用了一个入口，使用时仍需满足依赖和接口要求。
- 开关按包名保存在当前数据根目录的 `Settings/disabled.json`。同一包的所有版本共用一项。已打开的各空间立即生效。其他独立进程重开后读取新设置。
- 开关不改变作品修订、撤销历史和插件版本选择。单独交付环境不会带走本机设置。卸载要另外调用 `uninstall`。
