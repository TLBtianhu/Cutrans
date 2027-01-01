# 0.46 试听交接验收

测试用独立临时配置、已冻结的桌面和无界面应用。所有设备流都在最后一步静音。采样率为 48 kHz，硬件驱动可能在此后转换采样率。声音通过 CoreAudio 的实际回调，记录的是送到静音点之前的采样。设备响应时间不包括扬声器和声学延迟。没有外放听评时不要推断听感。

## 运行

按 AGENTS.md 先登记任务。在托管 run 内运行以下脚本。只测当前冻结版，不读取独立调音工程。

```sh
python3 -B tests/system/playback/device.py
python3 -B tests/system/scheduling/parallel.py
python3 -B tests/system/playback/playback_concurrency.py
python3 -B tests/system/playback/prepare.py --release "$RELEASE" --idle-seconds 40
python3 -B tests/system/playback/device_reuse.py --release "$RELEASE" --case all --rounds 3 --idle-seconds 40
```

声库测试另运行 `tests/system/resources/banks.py "$RELEASE" --receipts "$RECEIPTS" --installed "$LIBRARY" --device`。RELEASE 是已重打出厂包的发行目录，RECEIPTS 为本轮两份个人声库的打包记录，LIBRARY 是同一批本机数据的根目录。实际切换歌手、撤销、重开和导出只作用在临时环境。不会把声库嵌进安装镜像。

## 成功条件

- `playback-concurrency.json` 用等待 5 秒的渲染器验证两种启动方式。默认等到挂接设备，传 `waitReady=false` 后在原连接查询并取消。分别测附着桌面的 MCP、独立 MCP 和桌面上的取消按钮。检查首块出来前停止，回调计数和时间都没有前进。单独用全零 PCM 验证回调取到内容后进入 `phase=playing`，即使没有非零采样。
- `prepare.json` 把启动分开测。空工作区不请求设备。有明确试听目标时，单独打开它可以预热设备，但没有任何试听流收到采样。独立 MCP 请求相同的 3072 帧，逐样本核对结果，整个过程不应打开设备。往返耗时包含 WAV 封装及传输，不能直接当成实时渲染耗时。再测空素材、同一 WAV 配三个独立读取位置，区分首次加载、共用素材索引与回收后重建。
- `device-all-current-*.json` 保留每次短窗口、长窗口和同进程再播的结果。前两次分别空闲 40 秒再启动桌面，避免并行测试占用音频设备。短窗口固定 0.3 秒，须实际消费超过 50 毫秒且内容校验无误。记录设备和试听请求的绝对起点，两套记录中其他时间相对各自起点。取消后才完成的驱动启动也要记录，不能充作本次试听成功。
- `audio34.json` 核对签名程序、LLVM 与 SDK 的摘要，并测两路隔离 MCP 音频和两个共享桌面音频会话在同一次主线程停顿期间的持续播放。再单测两路 MCP，分别执行一次修改和跳转。六路均核对每个输出帧包含的左右声道的 Float32 位模式累积校验和。参考声音来自单独的按需采样，离线结果由 Python 根据实际变更帧重建监听过渡。跳转按指定位置直接开始，禁止混入旧内容。
- `stall-all.json` 包含 500、2000、5000 ms 的主线程停顿。修改从一条连接发送，另一条读回。发送、完成与读回均须发生在停顿期间。设备回调计数和内容时钟均须继续前进。核对窗口和 MCP 停止时的输出帧数、回调数与校验和。
- `parallel-all.json` 使用慢插件实际进入和退出时间作为判断依据。每个情形都要在该回调结束前完成其他连接的修改、复核和另一处增益修改，设备要在这期间得到修订后的采样。
- `playback-slow.json` 人为让第一次替换计算阻塞至少 120 ms。旧内容持续供声。与声音无关的修改不使实例内部状态失效，已改变的输入要产生新结果。计时从发出修改开始，包含这 120 ms。
- `banks33.json` 对足立レイ、重音テト分别测试 44.1、48、96 kHz 的分块结果，并在 48 kHz 持续元音上换歌手。stepAtSwitch 和 hardSwitchStep 使用同一切点的相邻采样。两者都可能带有原有波形斜率。firstEditDelta 与 hardEditDelta 使用同一时间点相对原歌手的变化量，更适合单独观察切换带来的变化。以设备校验和验证实际收到的整段音频，而非仅看计算结果。

`tests/system/playback/playback.py --unit` 补足确定性边界。跨环形缓冲区对齐、替换计算晚到、同一过渡内再次编辑、旧声音只有 32 帧可用、跳转、作品自身硬切、非整数采样率回调长度都单独检查。实时过渡由生产线程准备。设备回调只读已经发布的块，不执行 DSP、分配或等待。没有可用重叠或渲染超过全部预读量时，不承诺连续供声。
