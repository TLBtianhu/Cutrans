# Cutrans 的接续记录

当前接口为 [0.49](sdk/docs/Contract.md)，交接见构建 116。用 `python3 -B tests/release_layout.py` 核对发行快照，另加 `--compare-sources` 比对当前作者源码。只更新插件时用托管任务中的 `python3 -B tests/system/regression.py --current-plugins` 复核，见[复验入口](tests/integration/README.md)。

接手先读[开发哲学清单](docs/开发哲学清单.md)和当前交接。环境、插件和模型怎么存见[存储与分发规范](docs/存储与分发规范.md)。讨论创作流程、插件边界或分工时，可从长期开发清单了解目标、实测问题和待验证的设想。清单供选择任务，以用户本次要求为准。

## GitHub 同步

日常开发、构建和验收都在本地完成。只有用户明确要求更新 GitHub 仓库时才推送，之前的推送或强制推送指令只适用于当次操作。

## 目录边界

先查[源码地图](src/README.md)、[插件索引](docs/插件索引.md)、[构建入口](tools/README.md)和[测试入口](tests/README.md)。新增测试按验证的能力归类，构建号留在交接和验收记录中。搬迁文件后运行 `python3 -B tests/tooling/source_layout.py`，再实跑受影响的入口。作者产物放在 `plugins/dist`，默认模拟源和模拟用户分别使用 `dev/sources/main` 和 `dev/users/main`。正式程序和镜像进 `out/releases`，交付作品进 `out/works`。这些目录不能通过链接共享可写状态。

## 版本原则

当前测试阶段只维护最新版，不做向下兼容。新版只读写当前格式，不保留旧版解析、兼容分支或常驻转换工具。格式变化时，如有需要保留的作品，用一次性脚本将它们改成新写法。全部转换并在新版验证通过后，旧版程序和这次的脚本即可清理。旧版本清理与构建任务回收分开处理。

## 开发期插件原则

与不做向下兼容同等执行。开发期不设插件信任、授权确认、白名单或按环境许可。满足依赖和接口要求的本地插件可直接使用。包结构、文件完整性、接口与依赖一致性仍须验证，错误要能定位到具体包。插件的手动启停与合成实际需要的依赖分别维护。此约定只涉及 Cutrans 自己的插件流程，保留操作系统要求的权限和用户的账号、凭据设置。

新增或改动出厂插件要通过公开 SDK 在宿主源码以外完成构建验证。文件夹只组织引用，合成与素材依赖由内容推导，编辑者的选中、视角和临时布局不写入合成。

按[开发目录](docs/开发目录.md)区分插件作者保留的编译包、模拟服务器发布的仓库和模拟用户安装后的数据。相同 CTI 在三处出现是正常的。改作者产物不应改已发布内容或已装副本。检验下载时用空用户和显式来源，核对实际请求和安装收据。修改出厂插件时编辑 `plugins/src/<包名>` 和 `plugins/shared`。开发者产物在 `plugins/dist`，模拟源在 `dev/sources/<名称>`，持久用户在 `dev/users/<名称>`。三者与正式交付 `out` 独立。禁止相互链接、运行时回读开发源码、把用户目录当仓库或按构建号反复创建日常用户。临时用户和临时源放在托管 scratch。

## 每次开发的构建和收尾

- 开工先运行 `python3 -B tools/dev_task.py list`。长时间开发或并行构建前再运行 `python3 -B tools/dev_task.py space`。只读调查和单纯改文档无需建任务。凡是要另建编译环境、试打包应用或交给子代理独立编译，都要先用 `start 任务名` 注册。主代理分工时写明各自的唯一任务名、源码范围和验收方式。
- 在同一任务内反复用 `build 任务名` 或 `run 任务名 -- 命令`。不要另造未托管的缓存、复制整套仓库或把临时应用写进正式发行目录。两个任务共用源码时，事先划清改动范围。登记任务只隔离构建产物，不隔离源码。
- 临时测试用户目录、测试合成与素材副本、运行缓存、原始请求回包和逐帧输出放进 `$CUTRANS_SCRATCH_DIR`。只在托管命令内创建和修改，随验收成功回收。长期保留的 `$CUTRANS_PROOF_DIR` 每任务最多 256 MiB，只放精简报告、复现说明、关键截图和必要的试听或片段。超限先整理再重试，不自动删除证据。已回收任务停止写入，新一轮另建任务。
- 源码、原始素材、用户作品、正式插件包和待交付应用均放在回收目录之外。子代理交回改动、测试结果及记录路径，保留自己的构建现场，主代理统一收尾。
- 主代理确认改动已合入、交付物和验收资料已留存、相关进程已退出后，在仓库根执行 `python3 -B tools/dev_task.py finish 任务名 --merged -- 验收命令`。并行任务可在 `--merged` 前列出多个任务名，共用一次真实的主工程验收。不得用空命令或无关的成功命令代替验收。验收成功且安全检查通过才会自动回收。
- 结束前再运行 `list`，核对本轮任务和记录。失败、中断、目录被占用或检测到未知文件时保留任务现场，排查后复用同一任务重试。说明尚未回收的原因。
- 重启后，若确认仅挂载设备号改变，用 `python3 -B tools/dev_task.py reattach 任务名` 逐项核验。任务标识、目录编号和临时文件记录必须一致。重新挂接保留上次执行状态，中断的命令仍要复验。

## 磁盘空间与历史构建

- 主工程优先通过 `./tools/setup.sh` 或 `python3 -B tools/dev_space.py -- zig build …` 编译。托管任务和主工程入口在启动及退出时检查主缓存。根目录 `.zig-cache` 超过 **25 GiB** 时，空闲后只回收已识别的 Zig 生成物和相应索引，目标约 **10 GiB**。有编译进程、文件占用或无法核实时延后。可用 `python3 -B tools/dev_task.py maintain` 按同一规则重试。
- 可用空间低于 **30 GiB** 时先尝试回收主工程可再生缓存，复查后仍不足就暂停新构建，优先完成已有任务的不编译验收。不要绕过检查或手动清空整个目录。不得自动清除用户级 Zig 缓存、依赖包、正式产物或历史资料。
- 发布后查看 `python3 -B tools/dev_task.py releases` 和本次验收中的构建依赖清单。需要保留的作品改用当前格式，切换启动入口，在新版实际打开并验证。用 `releases --check "out/旧构建目录名"` 重查引用，另核对外部及动态依赖。候选仍须单独确认，禁止随构建回收删旧版、旧插件仓库或作品。

命令示例和重试方法见[开发任务与构建回收](docs/开发任务与构建回收.md)。

## 0.49 宿主与插件边界

当前只构建 build.zig、src/host、src/ui、src/desktop 与 vendor/nanoui。出厂业务包在 plugins/src，命名与清单一致。用 tools/plugins/plugin.py 单包构建，tools/plugins/publish.py 显式发布，tools/plugins/studio_user.py 选择用户。发布用冻结 SDK，SDK 依赖从 sdk/dependencies.json 指定的包目录生成。个人插件放到作者自己的开发目录。旧阶段的记录保留为历史资料。磁盘环境为 cutrans.environment/1，各合成按编号独立存成 .cut。内存快照为 cutrans/49，包清单要求 abi 49。

先读[公开约定](sdk/docs/Contract.md)和[运行时与编辑边界](sdk/docs/Runtime.md)。公开协议以 [Spec.md](sdk/docs/Spec.md) 和头文件为准。只在 `sdk/validator/` 和 `sdk/protocol.py` 修改公共规则。运行 `python3 -B sdk/protocol.py --generate --zig src/host/protocol.zig` 生成宿主副本和公开说明。冻结用 `--check` 逐文件核对。宿主的空目录构建不包含 SDK、业务包和作品。开发目录没有定制版 NanoUI 时，按 [补丁](tools/build/nanoui.patch) 开头的两条命令核对后应用。

先锁定公开接口和给作者的说明。宿主冻结用托管命令中的 `python3 -B tools/release/build_release.py --freeze`，核对用 `--check`，从干净目录独立重建用 `--rebuild`。SDK、签名程序、运行组件和构建输入发生变化时另起构建重新验收。离线测试入口在 tests/system/frozen.py。空用户与宿主安装测试不得复用开发缓存。

冻结后才给新作者 SDK 和签名程序。独立开发和验收禁止看宿主实现或替换原编辑器。用 `tools/plugins/factory.py` 重新打包出厂能力。运行 tests/system/accept.py、tests/system/packages/factory_matrix.py、tests/system/desktop/studio.py、tests/system/desktop/identity.py、tests/system/delivery/signal_av.py 和 tests/system/playback/stall.py。确认 GUI 停 5 秒时设备仍收到正确的连续样本，核对 GUI 和 MCP 的结束计量一致。用深浅主题检查实际截图，窄窗口也要能操作。

声音由运行时独立补充。操作控制端发布只读快照，音频设备回调只消费预先算好的 PCM。独立渲染实例之间不共享可变解码器。不能为方便试听引入额外合成投影或用增加缓冲掩盖主线程依赖。保存状态按 env.status 而非当前修订推测。只把当前格式的完整环境交给用户。

## 0.49 的来源与文件交付

保持身份的中间处理用 [publish.source](sdk/docs/Projection.md#沿用来源的目录)。只改处理参数，别在逻辑里再存一份上游目录。读取内容仍要经过每个处理插件。检查中间改指时，同时覆盖同键替换、直接编辑 CUT、撤销、跨环境复制和重开。环境表的 [memberOrigins](sdk/docs/Origins.md) 由宿主派生，不手写。临时选择只存在视图里。

先用 [capabilities 和 impact](sdk/docs/Impact.md) 核对可能的影响，按具体请求比较实际结果。整笔修改走 [transaction](sdk/docs/Transactions.md)，核对预演不占号、正式提交和一步撤销。[直接导出](sdk/docs/Output.md)指定新目录，生成环境素材另走采纳。验收核对文件内容、编号、修订、同名抢占、取消和大文件末尾。复验命令见构建 116。

## 0.49 的按需调用

先读[声明与选用](sdk/docs/Capabilities.md)和[发声接口](sdk/docs/Speech.md)。生成动作只声明自己需要的能力，不读取实现方的模型格式。提供者和消费者各自依赖约定包。替换验证应保留上层 CTI 原件，核对在空用户中不装原引擎、模型和录音也能根据台词发声。完成采纳后移除临时实现，重新打开环境比较输出和存盘依赖。

定长试听按本路实际交付的样本计数，包含全零内容。保留原来的墙钟播放和立即暂停实验。分别报告设备准备、内容生成、首个有效回调、实际消费和取消。运行资源默认只读汇总，取明细显式指定 instances。

## 0.49 的运行实例

按[调用身份](sdk/docs/Calls.md)只声明直接依赖。动态函数使用绑定到目标包的 Call，需要上下文的联合编译入口用 linked。一次计算共享输入、取消和临时区。实例按提供包和完整依赖摘要分开，析构前保留实际承载代码的镜像。测试替换时同时核对上层 CTI 原始字节、安装摘要、实际结果、创建与命中次数、卸载及重启。仅比较输出无法发现计算悄悄绕过共享资源。普通构造失败不能按预算拒绝处理。

按[资源计量](sdk/docs/Metering.md)区分临时区、输出缓冲、持有的存储、缓存重合字节和外部库的池快照。外部读数不能直接加到宿主总量。按[准备请求](sdk/docs/Preparation.md)区分缺省 request 和显式空对象。对比首播时核对启动到设备收到非零样本的总耗时，单独记录预热等待、空载和实际计算。桌面与 MCP 交接可用 [Pause](sdk/docs/Automation.md) 明确同步，再读回修订和内容。

开发时可先在托管任务运行 `python3 -B sdk/tests/test_protocol.py` 和 `python3 -B sdk/tests/test_instances.py`，提早发现协议声明与作者示例的差异。冻结后用 `python3 -B tests/integration/packages/kit.py` 实际解压独立 SDK 复验。用[无时间投影](tests/integration/packages/segments)对照带时间的预热。`--warmup` 接收代表请求字段的 JSON 对象，`'{}'` 沿用正式请求。不要为了让预热通过就给格式增加时间字段。

检查压力响应时同时核对 `runtime.trim` 的无参、warning 和 critical 三种行为。手动请求不能代表系统已处于持续压力。分别测量对象收缩、最后读者释放、系统物理计费与再次计算的开销。分配器和设备库可保留空闲页，单个插件不要接管整个进程的缓存上限。

先读[运行实例](sdk/docs/Instances.md)和[设备与流](sdk/docs/Monitoring.md)。按需借用和提前准备走同一个入口。安装、装载代码、创建运行实例和创建作品互不等价。不要在合成或视图里保存指针。按内容摘要和提供包的公开约定构造键，命中时仍用公开访问器记录依赖。共用只读资源，独立维护可变游标。不得让音频回调等待构造、析构、编辑会话或 GUI。

验收先核对输出内容，再比较冷启动、复用、回收后的重建和禁用预算的退路。用 runtime.resources 分别记录实例、调用临时区、仍由下游持有的存储和投影缓存。共用底层存储按分配计一次。通过公开分配器自动计量，第三方库和设备用外部票据区分已知、估计和未知，另测进程实际占用。构造前提示只用于预检。按提供包和传递依赖的完整安装摘要测试卸载。用 runtime.trim 测主动回收、并发借用、最后归还和退出。在 GUI 任务页检查同一现场。设备从创建到关闭单独计量，首回调和首个非零样本按流统计，保温期间的静音回调不得记作试听成功。短试听保留 0.3 秒脚本窗口，监听交接须同时核对逐样本结果、缺帧和改动生效时刻。

## 0.49 的编辑边界

先看 [VIEW](sdk/docs/ViewFiles.md)、[绘图区](sdk/docs/Geometry.md)和[独立作者说明](sdk/Claude.md)。空间随进程结束，具名视图可以单独绑定到用户目录的 `Views/<名字>.view`。只有明确设置「继续编辑」时，才在 Settings/resume.json 按环境标识和本机 profile 记录有序的文档 uid、文件名提示、观察者与视图名。改名按身份找回，重复身份不能猜。恢复不覆盖仍活动的视图。视图不进入环境依赖、分发、作品撤销与求值。未完成的手势、观察号、窗口和纹理不得持久化。

同一视图中按 entry 选择一份编辑现场。合成号、完整引用路径、现场名各有用途。可给同一目标保留多份现场，显式把多条路径绑定到同一份，或分别绑定。进入时由引用者映射位置并给出命中的成员。选定现场提供取景和工具。返回使用本次访问保存的父层。如果父现场已被改动，不覆盖它或改写另一个同目标现场。查询候选时不改返回路径。CUT 和 VIEW 都用 JSON 文本和补丁，现场 token、视图 generation 和作品 revision 独立。

缺包时保留原文，仍可修改其他字段。无法确认的路径或选择要保护原文件。只改一份时，后台写入复用未改现场的序列化结果，最终仍原子替换完整文件。核对保存期间其他连接能继续编辑、整进程关闭后重开、手改文本、重排、改指和强制中断，入口见 [复验说明](tests/integration/README.md)中的 tests/system/views/entries.py、tests/system/views/entry_controls.py、tests/system/views/identity.py、tests/system/views/missing.py、tests/system/navigation/trail.py 和 tests/system/views/view_files.py。

编辑器的投影、原图、交付图、窗口坐标各自有边界。外尺、画面和手势要用同帧的 plot 与实际布局。图外留白不能参与映射。通过 tests/system/views/geometry.py 和 tests/system/views/dynamic.py 测小数留白、两端、中点、裁切缩放和反向对数轴。由编辑器处理遮挡和复杂拾取。拿不到一一对应的横轴不能猜。标尺是否展示可随声明的编辑器状态变化。

出厂编辑器按独立包发布。表达标尺的方式由编辑器 presentation 声明，窗口只按 GUI 声明挂接取景与游标。求值只继承实际声明的请求字段。复验 tests/system/views/presentation.py、tests/system/evaluation/request.py、tests/system/evaluation/compute.py，移除编辑器再补回时核对原 VIEW、作品文件和实际投影。冻结后盲测只给公开 SDK、签名运行程序与运行必需的已编译服务。

视图身份由空间、观察者和视图名确定。编辑器私有设置属于自身的 schema。可共享的实例由提供包声明 viewTypes，由使用方显式声明 bindings。同一类型不代表同一实例。时间尺、轨道和波形需要相同取景时，共用一个实例。独立概览才创建另一份。静态画布不自动添加播放尺。详见[视图与实例](sdk/docs/Views.md)、[编辑器](sdk/docs/Editor.md)和[定位](sdk/docs/Location.md)。

不要把位置塞进投影或默认给请求补时间。区分本层 position、实际求值 request 和交付 delivery。引用者负责定位算法，宿主沿稳定路径保留分支和每层视图。验收需用两条连接跑 tests/system/views/states.py 和 tests/system/views/bindings.py，覆盖无时间位置、多层往返、显式共享、独立概览、旧手势和同一对象的并发编辑。新增图内目标查询复验 tests/system/delivery/target_pages.py，不得因翻页重新渲染画面。

触及播放尺和波形时，除常规时间线测试外，在托管任务运行 `python3 -B tests/system/playback/playback_range.py --release "$d"`，其中 `d` 是当前冻结目录。用外部给定的小数起点测试两端和中点，分别核对点选时间、取景和作品修订。

图内目标由编辑器完整发布，客户端按[本帧的裁框、点和键](sdk/docs/Frames.md#按需查图内目标)查询。默认页最多 64 项。确认没有目标前先核对筛选条件和翻页信息。换页不要重新观察，必须沿用同一帧。改过观察交付时，用 tests/integration/views/observations.py 复查同点重叠、桌面复看与跨连接操作。

指针按下、拖动默认只回草稿状态。仅确实需要读取本次逻辑的消费者传 `includeValues:true`，选中对象或看图无需整份值。具名视图已知行键用 `view.update` 选中，`view` 核对当前编辑器设置。改交互协议先更新 sdk/protocol.py 并生成声明，再分别检查舞台、嵌入检查器、嵌套画布和独立 MCP。用 tests/system/delivery/target_scope.py、tests/system/editing/cue_grid.py 与 tests/system/editing/split_precision.py 验证长表、位置、取景、实际拖动和重开。端到端核对已有作品用 tests/system/works/pinned_work.py。

以 [编辑器接口](sdk/docs/Editor.md) 和 [独立开发说明](sdk/Claude.md) 为准。合成的 schema 只定义作品逻辑，一份合成只有一个 projection。引用者只能拿到这个投影。播放器只解释投影。专用编辑器通过 ct_draw 和 ct_interact 读逻辑和当前视图，使用 editors.<键>.schema 声明工具、取景与选中。不要把这些内容塞进音画、request、合成草稿或通用计算缓存。按下的对象和拖动起点保存在单次 gesture 内。一次只改视图的操作不得产生作品修订或写入作品。已绑定的 .view 可以独立自动保存。

新编辑器用同一合成的两个观察者验证视角隔离、下游结果不变、取消、提交、撤销和重开。长表单只挂载可视区域和必要的预取行，测试可先 reveal，再按路径读值。核对编辑期间另一个窗口重排列表时不会把值写到错误对象。改动通用入口后先做无业务包构建，再运行 tests/system 的 accept.py 以及隔离测试。新构建冻结后，使用独立 SDK 重新接回插件并复验。

新增引用字段先说明时间关系，见[引用定位](sdk/docs/Location.md)。复杂映射由引用者在渲染与 ct_locate 中共用计算。用稳定路径区分重复引用，原位返回恢复上层视图，同步返回才反查。不能仅凭同名字段替用户改选。验证成员初选时同时检查通用表单、声明 focus 的自绘编辑器和另一位观察者。冻结后还要运行 tests/system/navigation/navigation_matrix.py、tests/system/navigation/time_authors.py 与 tests/system/desktop/sheets.py。五秒阻塞验收必须在主线程恢复前由另一连接读回改动，并复核实际设备回调中的新声音。

## 选择与时间复验

声明主选择用 [focus](sdk/docs/Editor.md#同一视图里的选择)。进入来源、同一具名视图、不同视图和嵌入的其他合成分别核对。测试里至少有同名或同键的不同对象，并检查只读观察、取消、重排、删除后直接撤销和先观察再撤销。批量填词一类操作必须明确目标范围，不能自动把丢失的一项转交给另一行。用 [选择联动](tests/system/editing/focus.py) 和 [独立温室编辑器](tests/authors/shared_selection/README.md) 复查通用行为。

引用映射由引用者维护。固定节拍参考和[速度表](plugins/shared/timing/Tempo.md)的职责分开，详见[节拍尺](plugins/shared/timing/Grid.md)。改过时间、播放或编辑器的代码，除常规回归外，按构建 92 交接检查负时间、共边、变速、原位松手、多人交接和保存重开。只在临时环境改实际作品，正式交付从通过验证的状态单独导出。

## 对象与多人编辑

按 [对象与并发](sdk/docs/Objects.md) 声明可独立重排的对象数组和局部选择。移动保留 `$id`，新建或复制行省略键，采样和坐标等按位置解释的数组不分配键。作者操作的目标以读取时的对象为准。GUI、MCP、CUT 文本和插件动作共用提交与校验，别在界面里重写合并逻辑。基于旧内容的修改携带 `revision`。运行时通过 write 或 patch 提交。桌面持有环境期间不要从外部覆盖 environment.json 或 Compositions 下的文件。

宿主通过公开访问器记录实际读取和输出依赖。按身份取行用 byKey，按位置取行用 at。两者的并发语义不同。测试无关修改能合并、同一字段不同值拒绝、改指和换序不会误写、冲突后输入可恢复。共编用 tests/system 下的 graph、local、gestures、attach 和桌面用例验证。发行目录只接收正式交付。


## 投影与按需读取

按[投影约定](sdk/docs/Projection.md)，跨合成选择使用来源 ref 和 member，格式声明 collections，生产者 publish 目录。不能穿透到另一个插件的私有逻辑。集合内部的运算由格式包和业务插件自己定义。读取范围随实际访问记录，包含位置、顺序、缺项、转交的数据和上游来源。验收要同时测无关变更不会重算、有关变更能立即生效、删除被引用对象被拦截。

[分层图像](sdk/docs/Layers.md)和[分轨音频](sdk/docs/Audio.md)使用公开协议。PCM 由提供者按内容时间对齐，下游只传递前瞻量，不能再次平移。不同混音布局属于同一合成的视图。变更这些能力时复测按键单取和整体取样的一致性，并使用独立生产者、接收者交叉核对。

## 第三方编辑器验收

编辑器声明 target 并依赖该目标包，以目标的公开逻辑 schema 和已声明动作编辑该合成。不可给宿主新增业务判断或再维护一套 editor 数据接口。编辑器可独立分发，编辑器的依赖不进入作品引用图。切换、移除、替换和按需安装后须核对环境导出与计算结果。用 observer、viewId、完整编辑器标识核对视图和手势的范围。

盲开发只给冻结的公开 SDK、对应逻辑 Schema 和作者自己的目录。不给原编辑器或宿主实现。独立写完后再由集成方对正式目标执行 GUI、MCP 和 CUT 验证。核对 candidates、catalog 和 selectKeys 时加入层级、局部读取、键换序、指向切换和最终整笔校验。不加兼容分支或信任管控。独立软件项目不参与验证。


## 0.49 资源、呈现和播放验收

公开版本、ABI 和构建号以版本源码与同一批冻结的 SDK 为准。可选资源按[资源协议](sdk/docs/Resources.md)使用。安装只增加候选，保存在合成中的实际选择才产生包依赖。只用于一次生成的模型与产出的素材分别验证。语音权重和个人声库留在本机数据目录，检查分发镜像和示例的真实内容。

嵌入编辑器须检查布局位置、完整包名、引用路径和实际来源。测试同名选项、重复挂载、停用回退、换源时旧手势失效，以及卸载界面后原作品重开。播放优化先做按需、仅缓存、带预测三组对照，再以实际作品做交叉复测。记录画面年龄、空窗、设备欠载、总计算量和进程常驻内存，命中率不能单独作为验收依据。见本轮交接。


## 0.49 运行与接入验收

遵循[交付协议](sdk/docs/Delivery.md)。异步任务在取消、失败、无人消费时同样要复核退出、join 和释放顺序。跨设备传递要数实际等待和读回次数。测共享缓存时分开记录在表和在途开销、整进程常驻集、系统物理计费和输出内容。测试程序和正式应用的结果分列。在途的借用和附件要活到最后一个使用者结束。

独立接入测试先在不提供 SDK 时冻结独立软件的源文件哈希、输入、输出与基线，再只给公开 SDK 和已签名的程序。分别统计原内核改动、适配实现、清单和测试。用同一内核同一输入比较冷启动、稳态计算和端到端交付。给出真实 GUI 与 MCP 的重开证据，写明未验证的性能与交互边界。

观察交付按 [Frames](sdk/docs/Frames.md) 区分求值参数、交付变换和当前视图手势。换主题或衬底后核对作品像素及透明度不变。复测 4K 取图时分列整链、滤镜、PNG、组包、首字节、客户端解析和同帧复看，保留相同原图的摘要。用 [Checkpoints](sdk/docs/Checkpoints.md) 处理历史状态时，比对冷算、顺播、跳转以及改变历史输入后重算的逐帧结果。按 [Scheduling](sdk/docs/Scheduling.md) 区分同画布和其他连接的等待，验证输入过期、取消和释放。


## 入口与视图

先看[公开入口](sdk/docs/Frontends.md)、[具名视图](sdk/docs/Views.md)和交接。首页、基础命令和运行时在空机上可用。服务按服务名选择，所需的 LLVM 包在安装后再载入。业务合成不要声明 GUI、MCP、编码器或主题偏好。单独的 GUI 插件可以依赖它自己需要的组件。编辑入口的安装、停用或替换不应改动合成依赖。桌面进程内的显示不经 PNG。需要文件或 MCP 媒体块时明确安装相应的编码器。

新用户测试先用 run 安装命令入口或 SDK 的 client.install_services。要测空机时不预装。用 serve 启动没有窗口的运行时，用 run --attach 和 mcp --attach 验证同一现场。独立窗口用 frontend 加载。观察者、视图和连接分开维护。验证同一视图多次挂接、不同视图隔离、取消笔画、断线后重连和最后一次保存。操作应从同一观察结果命中。

冻结后运行 tests/system/frontends/runtime.py、tests/system/views/shared_capture.py、tests/system/desktop/handover.py、tests/system/frontends/layout.py、tests/system/desktop/routes.py、tests/system/desktop/surfaces.py、tests/system/frontends/services.py、tests/system/frontends/install.py、tests/system/frontends/mcp.py，再做出厂插件与作品验收。测性能要分开计入首次 LLVM 编译、控件重建、渲染、等待和编码。密集对照分时执行。用相同输入交错运行、核对最后画面和修订。先独立量底层库，再跑签名应用。新增发布镜像用 tools/release/build_image.py，镜像只带应用和说明。独立 SDK 与本地仓库另行交付。


## 0.49 的工作区和播放

[根界面](sdk/docs/Workspace.md)由所选 GUI 的组件树决定。窗口只持有路由和挂接状态，不能把出厂按钮名或页面名写进宿主分支。布局输入不含整份作品。自动表单按目标类型和实际可用区域求值，检查失败时带上提供者、目标和字段位置。观察面按 key 维护挂接，观察者和 viewId 决定共享哪一份编辑状态。目标坐标用 [Automation](sdk/docs/Automation.md) 的可见像素和遮挡范围核对。跨编辑目标、重排、切换提供者时不得把上次按下的动作交给新对象。

按[依赖规则](sdk/docs/Availability.md)区分指定包 requires、所需服务 uses 与仓库推荐 installWith。要验证只装独立入口、替换候选、卸载原提供者、缺失后补齐、手动停用、环和在途退出。一次替换前后核对作品文件和相同参数的投影。独立验收从冻结的 SDK、签名程序、必要的已编译服务包开始，不传入源码路径或开发示例答案。

遵循[播放约定](sdk/docs/Prefetch.md)。离线精确采样、明确的下一个时刻和空闲预测分别记录。首帧准备不能阻碍声音设备。监看器记录真实取样与呈现时间，不把继承的旧图登记成新图。4K 须注明原片与显示区的实际像素，分开测解码、显示转换、调度夹具和签名桌面。在密集计时期间避免其他编译和批量截图。演示环境用 tests/system/authors/handoff.py 重组，当前交付用 tests/release_layout.py 核对。更新流程用 tests/distribution/eq_flow.py 和 tests/distribution/ui_install.py 实测。

## Zig、位码和平台

先看[源码地图](src/README.md)、[作者入口](sdk/Claude.md)、[平台](sdk/docs/Platforms.md)和[公共计算库](sdk/docs/Portable.md)。涉及承诺接口的变动先更新公开 SDK 与说明，再改运行时和业务插件。出厂有代码的包都用 `plugin.zig` 作为业务入口。系统适配单独放进 platform。跨语言采用 C 调用约定，禁止把系统对象塞进投影。只用声明的包可以没有入口。

跨平台验证要比对原始 CTI 和其中的位码摘要。按目标重编原生入口、跨编对象、翻译执行、目标机实际运行要分开报告。每个受支持目标都要核对打包、仓库标记、依赖闭包、首次编译、缓存重建和实际数值。入口更换不得污染作品或观察者状态。测试位置见 tests/integration。临时构建、盲测与运行实验同样遵守上面的任务登记和回收约定。


## 作品与监听的复验

遵循[监听约定](sdk/docs/Monitoring.md)。用相同视图的 `ct_draw` 验证音画观察和只取声音两条路径。作品参数、引用者和独立导出都不得隐式带上监听开关。两名观察者各有自己的视图，另开普通播放流做对照。图内隐藏、独显和拾取遵循当前视图，原有剪贴依赖保持有效。用 [monitoring.py](tests/system/playback/monitoring.py) 和 [visibility.py](tests/system/views/visibility.py) 交叉检查，二者均纳入联合回归。

改播放联动后实际运行 [follow.py](tests/system/playback/follow.py) 和 [follow_path.py](tests/system/navigation/follow_path.py)。检查跟随时手动跳转只脱离本窗口，主动共享后再允许改变来源。跨合成只按实际路径换算。首播从请求到首块与设备启动分别计时，使用签名桌面的短、长两种窗口并核对真实回调。不要用命令返回或已生成的缓冲区代替设备已经收到声音。
