# 插件来源和后台安装

桌面和附加到同一桌面的 MCP 共用一个下载任务。只在安装完成时把已核验的包挂到编辑空间里。下载、解压、读模型和核对摘要都在后台。下载不改开放作品锁定的版本，也不分配合成号。

## 看目录，再装需要的包

```python
# c 是客户端，path 为 HTTP(S) 源或本机仓库绝对路径。
import time
def wait():
    while True:
        status = c.call("download.status")
        if status["status"] != "running":
            if status["status"] != "ready":
                raise RuntimeError(status["message"])
            return status
        time.sleep(.05)

c.call("repository.refresh", path=path)
wait()
for row in c.call("repository.list")["packages"]:
    print(row["name"], row["title"], row["size"])
c.call("download.start", plugin="ct.edit")
print(wait())
```

可在 `path` 里用换行分隔多个源。支持 `hf:作者/仓库`、`hf-mirror:作者/仓库`、`ms:作者/仓库`。取目录时使用可读源中序号最大的一份。可以直接选本地仓库，无需联网。仓库根目录包含 `index.json`、`packages`、`objects`。

`repository.refresh` 提供的来源保存到本机 `Settings/sources.json`。省略 `path` 时沿用设置。传空字符串会清除本机设置，恢复默认。默认先看环境变量 `CUTRANS_SOURCE`，其次找应用旁的「插件仓库」文件夹。裸程序放在 bin 内时与 bin 同级，其他情况与程序同级。没有默认来源时需指定路径或网址。

每次同时只能指定以下一种安装目标。

- plugin 使用包名，选填 digest 锁定内容摘要。自动计算 requires 依赖，并按下方的安装预设补齐所需服务。可选数据包按需要另装。
- environment 使用本地环境名称。按环境登记的确切摘要补齐缺包，保留作品编号和已有版本。
- path 使用绝对路径。可选单个 .cti、带 package.json 的版本文件夹、插件目录或带 root.json 的数据根目录。多选可传 paths 字符串数组。根目录只处理 Packages。目录最多往下找两层，遇到收据就按整个版本安装，保留同包的附带文件。每项独立核验，坏包不阻止其他正确项安装。

## 安装预设

仓库的 `platform` 与[打包目标](Platforms.md)共用名字。无代码的声明或资源包为 `any`，公共计算库为 `portable64`，原生入口使用 `aarch64-macos`、`aarch64-linux-gnu`、`x86_64-linux-gnu` 或 `x86_64-windows-msvc`。索引必须和对应摘要的发行详情一致。安装一个包时，运行端也会逐项核对这次选择的依赖和服务。仅有一份通用计算库并不代表与它配套的播放器或编辑器已经适配这个平台。

仓库目录采用 `cutrans.repository/2`。发布者在 `index.json` 每个包的索引项和 `packages/包名.json` 中的每条 `releases` 记录里都写明 `services`、`uses` 和 `installWith`。这样按摘要选定具体版本时，也会采用它对应的安装预设。前两项来自插件清单。最后一项是服务名到推荐包名的映射，仅用于安装，未设置时写空对象。它不写进插件清单，也不会成为合成依赖。

例如 `ct.gui` 的服务信息如下。

```json
{
  "services": ["gui"],
  "uses": ["schema", "canvas"],
  "installWith": {"schema":"ct.ui.schema", "canvas":"ct.ui.canvas"}
}
```

在空配置中选择这个入口会安装四个包，分别为 `ct.gui`、它直接依赖的 `ct.timeline` 和两项服务的推荐实现。已有可用的第三方画布时，安装会沿用它，并补齐其余依赖。卸载原画布后无需重新下载它。安装时不更改作者设置的开关。需要指定实现时用 `download.start` 的 `plugin` 参数明确安装那个包。查询当前提供者、停用状态与不可用原因时用 [service.list](Availability.md)。

若没有当前可用的实现，先按进程的 [CUTRANS_PROVIDERS](Availability.md) 中该服务对应的包名查找。没有指定时，才查看安装预设。没有推荐或来源缺少对应提供包，安装会报告 `MissingService`。停用状态会保留，不能用停用的包来补齐所需服务。

### 从独立开发目录装服务

下面的用法读取 SDK 配套的平铺 CTI 目录。这里的 `folder` 包含 `index.json` 和各个 `包名.cti`，与压缩下载仓库的文件组织不同。无需事先装 MCP。

```python
from client import install_services

installed = install_services(host, home, folder, services="gui")
print(installed)
```

显式指定服务时，安装目录内提供所列服务的包及它们的依赖。只为 `uses` 引入的服务优先复用本机已经选中的实现。想明确安装目录里的默认画布，可以单独传 `services="canvas"`。传空列表不安装，省略 `services` 时明确安装目录中全部服务提供者。要安装某个具体的第三方包，也可用基础命令 `install` 传入 CTI 的绝对路径，再按需启用。客户端不会自动联网，安装失败时先前已成功安装的包保留。

## 查看进度或取消

refresh 和 start 启动后台任务。download.status 和 repository.list 都能查看进度，后者还返回当前来源最近成功读取的 packages 和 serial。更换来源时立即清空旧目录。

| 字段 | 读法 |
| --- | --- |
| status | 初始 idle，运行中 running，完成 ready，用户取消 cancelled，失败 failed |
| stage、error、message | 阶段说明、错误码、失败原因和相关路径。部分失败时也要看 installed |
| source、plugin | 当前来源。运行中 plugin 表示指定的目标插件，结束时表示首个新安装的包。无对应项时为空字符串 |
| bytes、total、unit | 已完成量、总量、计量单位。byte 按压缩后分块字节计，package 按本地包数计。核对依赖时总量可能未确定 |
| reused、installed | 复用已装版本的文件字节数、本次新安装的包数 |

download.cancel 发出取消请求。等到状态退出 running 再发新任务。中断后保留已下载分块，重发同一请求即可续传。安装时先在私有目录组装，所有文件核验通过后才整体改名就位。如果进程意外结束，下次安装会回收带本程序标记且已解锁的临时目录。已发布的依赖保留。重新提交相同内容会跳过已安装的版本。任务进度和包安装都不进入作品历史。
