# 0.49 试听交接验收

测试用独立临时配置、已冻结的桌面和无界面应用。所有设备流都在最后一步静音。采样率为 48 kHz，硬件驱动可能在此后转换采样率。声音通过 CoreAudio 的实际回调，记录的是送到静音点之前的采样。设备响应时间不包括扬声器和声学延迟。没有外放听评时不要推断听感。

## 运行

按 AGENTS.md 先登记任务。在托管 run 内运行以下脚本。只测当前冻结版，不读取独立调音工程。

```sh
python3 -B tests/system/playback/device.py
python3 -B tests/system/scheduling/parallel.py
python3 -B tests/system/playback/playback_concurrency.py
python3 -B tests/system/playback/cancel_instance.py --release "$RELEASE"
python3 -B tests/system/playback/audition.py --release "$RELEASE" --idle-seconds 40
python3 -B tests/system/delivery/wave_pcm.py --release "$RELEASE"
python3 -B tests/system/playback/prepare.py --release "$RELEASE" --idle-seconds 40
python3 -B tests/system/playback/device_reuse.py --release "$RELEASE" --case all --rounds 3 --idle-seconds 40
```

声库测试另运行 `tests/system/resources/banks.py "$RELEASE" --receipts "$RECEIPTS" --installed "$LIBRARY" --device`。RELEASE 是已重打出厂包的发行目录，RECEIPTS 为本轮两份个人声库的打包记录，LIBRARY 是同一批本机数据的根目录。实际切换歌手、撤销、重开和导出只作用在临时环境。不会把声库嵌进安装镜像。

## 追查首块耗时

把 `REFERENCE` 指向参考发行目录。每版使用自己的签名程序、SDK 和插件。参考版 ABI 不同时，加 `--reference-probe /完整路径/test.decode.clock.cti` 指向用该版 SDK 单独编出的探针。计时期间不要同时编译其他项目或做密集性能试验。

```sh
python3 -B tests/system/playback/first_block.py --release "$RELEASE" --reference "$REFERENCE" --rounds 4
```

`first-block.json` 记录从剪辑经混音、分轨到两份单声道 WAV 的同一请求。每组离线测试都是新用户，首次取样后在原进程重复一次，再用同一用户重启进程。每次取 3,072 帧，按 48 kHz 算是 64 毫秒，逐样本核对双声道 PCM。两次启动都不能打开设备。

- `factory` 使用原包。宿主在 `observe_ns` 内求值，在 `delivery_ns` 内调用 WAV 服务并转 Base64。`wire_ns` 只计 MCP 结果组包和写入。客户端的 `roundtrip_ns` 包括发送请求和解析回复。各列中位数分别计算。
- `probe` 用独立计时插件转调同一份 `ct.decode`。两份素材各记录一次查询入口和解码，前者可能包含首次链接或装入库，后者包括取得素材、创建或复用索引和实际取样。`remaining_observe_ns` 是同次求值扣掉这两项的余量，还包括图遍历和其他包的加载。重复请求复用上次投影时可能不调用解码器。探针有额外开销，两组结果分开看。
- 当前版离线计时额外使用 `CUTRANS_MEDIA_TIMING=1`。按 CTI 摘要提取 `CT_NATIVE`，核对解码库冷启动只编译一次，重开命中原生缓存。依次计入准备路径和系统框架、等待同镜像构建、文件校验、生成原生对象（含建立临时文件）、链接、校验与发布、装入本机动态库。等待和解析 LLVM 入口可能发生在这些步骤之前。记录的是墙钟时间，包含该段可能的线程等待。
- 加 `--prepared` 给当前版另建一个新用户，用同一参数提交 `runtime.prepare`，等后台准备完成并丢弃记录后再正常取样。分开看提交、准备、正式请求以及从提交到最终交付的总时长。总时长含轮询与丢弃记录，不能把这几列相加。此组解码库记录覆盖提前准备和实际取样。
- 加 `--desktop`，每轮再给两版各建一个新用户，实际启动一次签名桌面，在 0.3 秒窗口内复核设备回调的全部样本。桌面不打开分段日志。同时检查从启动到播放请求、请求到首个非零样本、启动到首个非零样本，避免优化只把等待挪到启动阶段。交错运行时没有额外空闲间隔。要检验空闲后的首次播放，还需单独运行 `device_reuse.py`。

## 设备空闲后的独立短窗口

在三次独立托管命令中按顺序运行。每次建空用户、安装对应签名版本的包并等待 40 秒。不要在等待期间使用音频设备。即使某一次未通过，保留报告后仍独立执行其余两次。

```sh
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/playback/device_wake.py --release "$REFERENCE" --wake immediate
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/playback/device_wake.py --release "$RELEASE" --wake immediate
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/playback/device_wake.py --release "$RELEASE" --wake ready
```

入口把[试验选项](device_wake.patch)应用到托管目录内的临时副本。用 `immediate` 时打开目标后立即播放。用 `ready` 时先在同一桌面停留 1.5 秒，验收必须确认设备首次回调发生在按播放之前，同时该路使用同一设备代次。三次播放窗口始终为 0.3 秒，要求实际回调消费超过 50 毫秒，核对全部已消费的样本。附加试验不会覆盖主试验。空闲间隔不证明硬件进入休眠。设备回调计量后静音，不能由这些数据推断外放延迟。

## 定长试听与手动暂停

原来的短窗先按播放，经过脚本指定的 0.3 秒再按暂停。保留设备启动慢导致少听或没有听到的记录。两版对照可把两个 `immediate` 试验再按相反顺序各做一次，分别记录每轮的空闲间隔、设备启动、首块就绪、首次实际取样和消费长度。不要把 `ready` 条件与立即播放合并。

[定长试听](audition.py)另测用户明确要求听满 14,400 帧的情况。桌面直接点试听，后续只读结尾位置和回调记录，不用暂停命令控制长度。检查窄窗在 1.25 秒开始试听 3,073 帧，停在第 63,073 帧。长区间分别从窗口和另一条 MCP 连接主动停止。两种主题的截图和 `audition.json` 放在任务的 proof 目录。

MCP 检查 1 帧、负起点、全零、末块不足、越界参数、禁止跳转和三路并发。两位观察者分别独听左、右声道，普通作品流同时播放。停掉其中一路后，另一位的进度和作品输出都须正确。最后一路播完后不轮询，经过空闲期限再查设备是否关闭，随后释放会话。每次取样都按原始整数信号独立计算双声道的校验和。

## 成功条件

- `wave_pcm.py` 将标准 PCM16、带奇数长度 JUNK 块和 WAVE_FORMAT_EXTENSIBLE 的内容分别与源整数对照。换采样率和素材偏移后，整段读取与在第 3,072 帧切开读取必须逐字节一致。还要用零实例预算重跑，检查释放索引后保留的游标仍能工作。
- `playback-concurrency.json` 用等待 5 秒的渲染器验证两种启动方式。默认等到挂接设备，传 `waitReady=false` 后在原连接查询并取消。分别测附着桌面的 MCP、独立 MCP 和桌面上的取消按钮。检查首块出来前停止，回调计数和时间都没有前进。单独用全零 PCM 验证回调取到内容后进入 `phase=playing`，即使没有非零采样。
- 定长用例还在生产者内拒绝超出区间的任何请求，检查末次只读取 1 帧。另让第二块计算停顿 5 秒，此时主动停止，已消费量须恰好是第一块的 3,072 帧，不能等这个插件返回后才能停。
- `cancel-instance.json` 分开计量停止命令与后台计算退出。探针分配 1,024 字节后每隔约 5 ms 检查取消，未取消则运行至少 1.5 秒。等运行时实报正在构造后立即停播，独自构造应释放全部存储。再等第二路已经排队，分别取消构造者和等待者。每次只记一路取消，另一方要完整收到 3,073 帧。取消构造者时由等待者接手。只取消等待者时，原构造者仍能正常完成。不会检查取消的插件另用上面的五秒阻塞验证。
- `prepare.json` 把启动分开测。空工作区不请求设备。有明确试听目标时，单独打开它可以预热设备，但没有任何试听流收到采样。独立 MCP 请求相同的 3072 帧，逐样本核对结果，整个过程不应打开设备。往返耗时包含 WAV 封装及传输，不能直接当成实时渲染耗时。再测空素材、同一 WAV 配三个独立读取位置，区分首次加载、共用素材索引与回收后重建。
- `retarget` 在同一临时用户中切换桌面合成。MCP 应只看到当前窗口的一份预热任务，窗口改变尺寸后编号不变。预热完成后再由 MCP 将嵌套混音的右轨静音。按桌面播放按钮，逐帧累积校验应符合左轨独奏，不能先听到预热时的双轨。
- `device-all-current-*.json` 保留每次短窗口、长窗口和同进程再播的结果。前两次分别空闲 40 秒再启动桌面，避免并行测试占用音频设备。短窗口固定 0.3 秒，须实际消费超过 50 毫秒且内容校验无误。记录设备和试听请求的绝对起点，两套记录中其他时间相对各自起点。取消后才完成的驱动启动也要记录，不能充作本次试听成功。
- `audio34.json` 核对签名程序、LLVM 与 SDK 的摘要，并测两路隔离 MCP 音频和两个共享桌面音频会话在同一次主线程停顿期间的持续播放。再单测两路 MCP，分别执行一次修改和跳转。六路均核对每个输出帧包含的左右声道的 Float32 位模式累积校验和。参考声音来自单独的按需采样，离线结果由 Python 根据实际变更帧重建监听过渡。跳转按指定位置直接开始，禁止混入旧内容。
- `stall-all.json` 包含 500、2000、5000 ms 的主线程停顿。修改从一条连接发送，另一条读回。发送、完成与读回均须发生在停顿期间。设备回调计数和内容时钟均须继续前进。核对窗口和 MCP 停止时的输出帧数、回调数与校验和。
- `parallel-all.json` 使用慢插件实际进入和退出时间作为判断依据。每个情形都要在该回调结束前完成其他连接的修改、复核和另一处增益修改，设备要在这期间得到修订后的采样。
- `playback-slow.json` 人为让第一次替换计算阻塞至少 120 ms。旧内容持续供声。与声音无关的修改不使实例内部状态失效，已改变的输入要产生新结果。计时从发出修改开始，包含这 120 ms。
- `banks33.json` 对足立レイ、重音テト分别测试 44.1、48、96 kHz 的分块结果，并在 48 kHz 持续元音上换歌手。stepAtSwitch 和 hardSwitchStep 使用同一切点的相邻采样。两者都可能带有原有波形斜率。firstEditDelta 与 hardEditDelta 使用同一时间点相对原歌手的变化量，更适合单独观察切换带来的变化。以设备校验和验证实际收到的整段音频，而非仅看计算结果。

`tests/system/playback/playback.py --unit` 补足确定性边界。跨环形缓冲区对齐、替换计算晚到、同一过渡内再次编辑、旧声音只有 32 帧可用、跳转、作品自身硬切、非整数采样率回调长度都单独检查。实时过渡由生产线程准备。设备回调只读已经发布的块，不执行 DSP、分配或等待。没有可用重叠或渲染超过全部预读量时，不承诺连续供声。
