# MCP 操作与引用定位字段

本页由 [protocol.py](../protocol.py) 生成。在 SDK 根目录运行 `python3 -B protocol.py 工具名` 查看完整的输入 Schema。
不指定工具名时输出整个工具清单。连接宿主后用 `Client.tools()` 查询同一份声明。
操作另一入口的已有视图前，先用 [view.list 和 view.attach](Views.md) 获取当前目标与视图状态。
查看或回收本进程闲置资源时，参阅[运行时资源](Runtime.md#运行时资源)。

## runtime.resources 的 instances

省略时返回全局摘要。传 `"all"` 附上全部行。传对象按下表筛选、续页，见[计量示例](Metering.md)。

| 字段 | 类型 | 约束 | 默认值 | 用途 |
| --- | --- | --- | --- | --- |
| `provider` | string | `^[A-Za-z][A-Za-z0-9_.-]{0,179}$` | — | 精确匹配实例所属的提供包名。 |
| `instance` | integer | ≥ 1，≤ 9007199254740991 | — | 精确匹配本进程内的实例号。 |
| `after` | integer | ≥ 0，≤ 9007199254740991 | 0 | 只读号码大于此值的实例。续页传上次的 entryPage.nextAfter。 |
| `limit` | integer | ≥ 1，≤ 256 | 64 | 本页最多返回的实例数。 |

## 观察和复看的 targetQuery

| 字段 | 类型 | 约束 | 默认值 | 用途 |
| --- | --- | --- | --- | --- |
| `key` | string | `^[^\u0000]+$` | — | 完整图内键，精确匹配。 |
| `action` | string | `^[^\u0000]+$` | — | 编辑器给出的动作名，精确匹配。 |
| `offset` | integer | ≥ 0，≤ 9007199254740991 | 0 | 跳过过滤后的前几项。 |
| `limit` | integer | ≥ 0，≤ 256 | 64 | 每页最多返回几项，0 只要计数。 |
| `fields` | array | — | — | 只取指定列，可选 key、action、x、y、w、h、label、unit、value。省略取全部已发布的列。 |
| `count` | boolean | — | true | 是否取精确匹配总数 targetCount。若只想逐页找目标，设为 false。 |
| `cursor` | string | `^[^\u0000]+$` | — | 沿用本帧、区域、key 和 action，传回上页的 nextTargetCursor。不能同时传 offset。 |

坐标、裁框和续读见[图内目标](Frames.md#按需查图内目标)。

## playback.start 的试听来源

按[视图试听](Runtime.md#按视图试听)时，下列三个字段必须同时传入，不能传 player。播放作品时省略三项，按需指定 [player](Runtime.md#选择播放器)。

| 字段 | 类型 | 约束 | 默认值 | 用途 |
| --- | --- | --- | --- | --- |
| `editor` | string | `^[A-Za-z][A-Za-z0-9_.-]{0,179}/[A-Za-z][A-Za-z0-9_.-]{0,179}$` | — | 提供监听的完整编辑器标识，写作包名/编辑器键。 |
| `observer` | string | `^[^\u0000]+$` | — | 空间中的观察者，多个入口可显式挂接。 |
| `viewId` | string | `^[^\u0000]+$` | — | 观察者名下的视图标识。 |

连续播放和[定长试听](Monitoring.md#定长试听)共用上述来源。按 48 kHz 计，lengthFrames=14400 表示听满 0.3 秒内容。

## locate 的 request

| 字段 | 类型 | 约束 | 默认值 | 用途 |
| --- | --- | --- | --- | --- |
| `position` | object | — | — | 插件定义的位置对象。未指定时，导航沿用当前层的位置，独立试查传空对象。 |
| `reverse` | boolean | — | false | 按来源的位置反查引用者。 |
| `anchor` | object | — | — | 进入时引用者的位置，供映射函数选择解。 |
| `branch` | string | `^[^\u0000]+$` | — | 分支的稳定标识。 |
| `member` | object | — | — | 当前侧投影的成员，集合和键都要给出。反查时两侧对调。 |

position 的字段由映射插件解释。path 在工具最外层提供，宿主调用 ct_locate 时把它加入 request。

## positions 中的每一项

| 字段 | 类型 | 约束 | 默认值 | 用途 |
| --- | --- | --- | --- | --- |
| `position` | object | 必填 | — | 映射到对侧的位置。数据的单位、维度和约束由插件解释。 |
| `branch` | string | `^[^\u0000]+$` | — | 分支的稳定标识。 |
| `label` | string | `^[^\u0000]*[^\u0000\u0009-\u000D ][^\u0000]*$` | — | 显示标题，可重复。不用于反查。 |
| `member` | object | — | — | 当前侧投影的成员，集合和键都要给出。反查时两侧对调。 |
| `confirm` | boolean | — | — | 只有一个候选时也需调用者显式选择，例如定格段没有唯一反解。 |

## member

| 字段 | 类型 | 约束 | 默认值 | 用途 |
| --- | --- | --- | --- | --- |
| `collection` | string | `^[A-Za-z][A-Za-z0-9_]*$`，必填 | — | 投影的公开集合名 |
| `key` | string | `^[A-Za-z0-9_-]{1,64}$`，必填 | — | 集合内的稳定 $id |

例如 `{"collection":"tracks","key":"vocal"}`。此格式用于定位，合成逻辑里 member 字段的集合已由 Schema 指定，仍存键字符串。详见[引用定位](Location.md)。

## 工具清单

| 工具 | 必填参数 | 可选参数 | 用途 |
| --- | --- | --- | --- |
| `service.list` | — | service | services 列出可用服务，providers 另列每个提供包的启用、可用、选中状态和错误。无需打开编辑空间。 |
| `service.call` | service input | name | 调用已安装服务，可用 name 指定提供包。返回对象的 value 字段为服务结果。 |
| `runtime.prepare` | space id | request player revision | 异步准备指定合成的代码。显式传 request 时按该请求预热一次，可查进度或取消。 |
| `runtime.resources` | — | instances | 只读查询本进程的实例、内存、缓存和音频设备摘要。instances 传对象按页查明细，传 all 取完整报告。 |
| `runtime.trim` | — | level instances | 省略 level 时销毁本进程闲置实例并请求关闭空闲音频设备。也可按压力级别回收。返回本次回收结果与资源摘要，可用 instances 指定 all 附带全部明细。 |
| `locate` | space id path | request revision | 按引用的稳定路径查询来源和位置。request.member 用公开集合与成员键定位。不切换视图。 |
| `nav.enter` | space id path | request revision observer viewId | 通过指定 ref 进入来源，保存原视图。request 传 position 和可选的 choice 候选序号。 |
| `nav.back` | space | request revision observer viewId | 回上层原位置。要跟随子层游标，在 request 传 sync=true 和可选的 position。 |
| `nav.state` | space | observer viewId | 查看当前观察视图的导航状态。 |
| `nav.clear` | space | observer viewId | 清除此观察视图的导航历史。 |
| `plugin.set` | plugin enabled | — | 在本机启用或停用插件入口，保留已有作品的运算依赖。 |
| `repository.refresh` | — | path | 在后台刷新可下载目录，path 可指定本地目录或仓库地址。 |
| `repository.list` | — | — | 列出可下载的软件包。 |
| `download.start` | — | plugin digest path paths environment | 后台安装插件或本地包，也可以按环境补齐依赖。 |
| `download.status` | — | — | 检查下载安装的进度和结果。 |
| `download.cancel` | — | — | 取消正在进行的下载。 |
| `create.plan` | space plugin | current values revision | 按 Schema 试配连接，可传 current 优先使用的来源号。返回创建参数，不发号。 |
| `env.status` | space | — | 读取内存修订、落盘修订及保存错误。 |
| `env.flush` | space | — | 等待当前环境的内存修改持久化。 |
| `playback.start` | space id | t lengthFrames session silent player editor observer viewId waitReady | 播放作品可指定 player。按视图试听须同时指定 editor、observer 和 viewId，不能带 player。t 为起点秒数。指定 lengthFrames 后按实际消费的帧数结束。silent 为真时照常计量，送出静音。 |
| `playback.list` | — | — | 查询播放会话、来源、时间、挂接情况和音频输出设备状态。监听失效后保留错误和计量到 playback.stop。 |
| `playback.status` | session | — | 读取播放状态 phase、等待项 waitingFor、已消费帧数 consumedFrames、监听来源、启动计时、设备回调、欠载及切换记录。 |
| `playback.seek` | session t | — | 把连续播放移动到内容时间 t 秒。定长试听保持原区间，重新选段须另起会话。 |
| `playback.stop` | session | — | 立即停止并释放指定会话，返回最后的计量。已播完的定长试听保留 completed 结果。 |
| `blank` | — | — | 打开独立空白编辑空间。 |
| `plugins` | — | space | 列出插件的完整声明。指定 space 时为该空间实际使用的版本，省略时为各插件最新的一版。 |
| `library` | — | — | 列出大文件夹里每个插件的全部版本、大小、使用它的环境，以及读不出来的包。 |
| `uninstall` | plugin | digest force | 卸载插件。digest 为摘要或其开头，只卸这一版，省略时卸下全部版本。被已关闭的环境引用时须指定 force。仍被打开的空间使用时请先关闭相应空间。 |
| `editors` | space id | slot | 列出目标合成可用的完整编辑器标识。给出 slot 时只返回适合该位置的编辑器，按首选和完整标识排序。 |
| `rename` | space id title | revision | 重命名合成。 |
| `env.list` | — | — | 列出磁盘环境和打开的空间。 |
| `env.import` | path environment | — | 从目录导入独立环境，保留编号。 |
| `env.save` | space environment | — | 把当前空间另存为新的本地环境。原空间保持不变。 |
| `env.export` | path | environment space includePackages | 向新目录导出整个环境，environment 和 space 任选一个。 |
| `env.copy` | space from roots | revision sourceRevision | 从另一已打开空间按引用闭包复制并重新编号。 |
| `folder.set` | space name ids | revision | 替换文件夹引用，空数组删除分组。 |
| `asset.import` | space path | title revision | 从绝对路径导入素材。 |
| `asset.delete` | space id | revision | 移除未被引用的素材。 |
| `asset.export` | space id path | — | 将素材写到未占用的绝对路径。 |
| `assets` | space | — | 列出环境中的素材。 |
| `candidates` | space id path | revision editor observer viewId action args | 查询逻辑、指定编辑器视图或动作草稿字段的可选值和显示名称。path 相对于表单，editor 与 action 互斥，args 仅用于动作。动作的 path 为空字符串时返回按当前 provider 展开后的 schema。 |
| `catalog` | space id collection | query revision | 读取投影公开的集合及其稳定键。 |
| `view.create` | space observer viewId | id position focus states | 创建内存视图并挂接。用 view.save 选择是否独立保存。 |
| `view.entries` | space observer viewId | — | 列出当前现场名、各现场的目标和显式绑定。 |
| `view.store` | space observer viewId entry | — | 以新名字复制并切到当前现场的副本。 |
| `view.recall` | space observer viewId entry | — | 取回指定现场及其最后一次导航。 |
| `view.bind` | space observer viewId entry | via unbind | 为当前合成指定默认现场，via=true 只绑定当前引用路径。unbind=true 取消该项。 |
| `view.forget` | space observer viewId entry | — | 删除未激活的现场及指向它的绑定。 |
| `view.read` | space observer viewId | entry path | 读取已挂接的视图文档及 token。给出路径只读局部。 |
| `view.write` | space observer viewId token document | entry preview | 按整份文档版本提交视图，可仅试算。 |
| `view.patch` | space observer viewId token patches | entry preview | 按文档路径修改视图，不编辑作品。 |
| `view.batch` | space changes | preview | 同时校验并提交多份已挂接视图，任何一项冲突则不修改。 |
| `view.save` | space observer viewId name | autosave template replace entries | 保存到本机 Views 下的具名文件。默认绑定自动保存，通用模板只保存副本。 |
| `view.open` | space observer viewId name | autosave id mapping | 把文件加载到新视图并挂接。默认独立副本，id 用于通用模板。 |
| `view.saved` | — | name | 列出本机视图文件。给出 name 读取磁盘文档。 |
| `view.flush` | — | — | 等待视图文件和恢复记录写入，报告后台错误。 |
| `view.remember` | space items | profile | 为本环境记住指定的自动保存视图及其顺序，第一个为主视图。 |
| `view.resume` | space | profile | 按本机记录在新空间恢复视图和挂接，已存在的同名视图优先。 |
| `view.attach` | space observer viewId | — | 让本连接使用已有视图。重复挂接只返回当前状态。 |
| `view.detach` | space observer viewId | — | 离开视图，取消本连接的手势。可再次挂接。 |
| `view.list` | space | observer viewId | 查询具名视图、目标、位置、焦点、状态实例和本连接挂接状态。 |
| `view.update` | space observer viewId | id position focus states generation | 更新已挂接视图的指定字段，传 generation 可以拒绝覆盖较新的视图。 |
| `view.close` | space observer viewId | — | 关闭已挂接且无人共用的视图。要保留视图请改用 view.detach。 |
| `view` | space id | editor settings observer viewId | 选择目标合成的编辑器或其设置。跨连接共享前用 view.attach。 |
| `pointer` | space observation phase | observer viewId x y pressure includeValues | 以编辑图的像素坐标操作，整笔沿用一个观察号。按下和拖动默认只回预览状态。 |
| `job.start` | space id name args | plugin request revision output | 在只读快照上启动后台动作。带 output 时直接交付文件，无须采纳。 |
| `job.list` | space | — | 列出当前空间的后台任务。 |
| `job.status` | space job | — | 读取进度及冲突状态。 |
| `job.cancel` | space job | — | 请求取消后台任务。 |
| `job.discard` | space job | — | 撤回本次需求并移除任务记录，保留已导出的文件。 |
| `job.observe` | space job | request player | 预览后台结果。 |
| `job.commit` | space job | — | 检查读取前提并原子采纳结果。 |
| `install` | path | — | 从本地绝对路径安装插件，可以是 .cti 文件，或带 package.json 的包文件夹。不同版本并存。 |
| `env.create` | environment | — | 新建空环境。 |
| `open` | environment | — | 打开环境，返回空间标识 space。 |
| `create` | space plugin | title values revision autoConnect current rebind | 创建合成。传 autoConnect=true 使用创建方案，可传 current 指定来源。复制并改指一处时，传 revision 和 rebind，省略 values、autoConnect、current。 |
| `state` | space | observer viewId | 读取空间状态和修订号。 |
| `read` | space id | path revision references metadataOnly | 按路径读取合成逻辑。metadataOnly=true 时省去逻辑值，仅返回合成描述。返回的 stablePath 和 revision 可用于 patch。references=true 另列本合成和它直接引用的来源被哪些位置使用。 |
| `observe` | space id | request revision observer viewId editor player preview stats delivery appearance demand demandTarget targetQuery valueRange | 取投影或编辑图。request 决定运算，delivery 决定图像交付。裁框内目标默认给前 64 项，用 frame.targets 续读。若发布了 plot，沿用原图绘图区。值投影可用 valueRange 分段读取。 |
| `value.read` | space result | valueRange | 取同一结果指定范围的 JSON 文字，沿用原修订和请求，不重新求值。 |
| `value.release` | space result | — | 归还分段观察的结果编号，不改作品。 |
| `frame.get` | space frame | delivery targetQuery | 从原图重新交付，不重算。裁框相对原图，返回与新裁框相交的目标。若发布了 plot，沿用原图绘图区。 |
| `frame.targets` | space frame | targetQuery | 按已保存的裁框查询目标，不新建帧、不取像素。按发布顺序分页，坐标仍在原图上。若发布了 plot，沿用原图绘图区。 |
| `frame.point` | space frame x y | targetQuery | 将交付图坐标映回原图，只列包含返回坐标的候选。交互还需所属编辑视图的有效 observation。若发布了 plot，沿用原图绘图区。 |
| `frame.stats` | space | — | 检查会话帧保留池和进程共享图的实际分配与复用计数。 |
| `frame.list` | space | — | 列出本空间仍保留的帧，desktop 标记来自桌面的帧。 |
| `frame.release` | space frame | — | 归还一个帧号。不改作品。 |
| `frame.watch` | space enabled | — | 为这个空间开启或停止保留桌面实际显示的观察图。 |
| `frame.show` | space | frame observer viewId | 让已打开的桌面只读展示一帧，省略 frame 恢复原画面。 |
| `preview` | space id patches | request revision target compare stats includeBefore | 试算应用补丁后本合成或下游的投影。可对照指定取样的前后结果，不产生作品修订。 |
| `capabilities` | space id | revision | 查询此投影可用的处理工具、插入位置、播放器和编辑器。 |
| `impact` | space id | revision path | 沿引用反查可能受影响的下游及路径。指定取样的实际变化用 preview 核对。 |
| `transaction` | space revision steps | preview target request stats includeBefore | 在同一草稿中创建、复制、修改和改指。可先预演，正式提交只产生一次撤销。 |
| `patch` | space id patches | revision | 按顺序应用 JSON Patch。add 和 replace 需传 value。 |
| `write` | space id values | revision | 提交完整的合成逻辑。 |
| `action` | space id name args | plugin request revision | 调用插件动作，名称和参数可用 discover 查询。 |
| `undo` | space | revision | 撤销上一次编辑。 |
| `redo` | space | revision | 重做上一次撤销的编辑。 |
| `delete` | space id | revision | 删除合成。 |
| `discover` | plugin | space | 查询插件的公开声明。 |
| `batch` | space edits | revision | 一次提交多份编辑，每项传 id 和 values 或 patches。 |
| `close` | space | — | 关闭空间。 |
