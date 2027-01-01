# 双路时差仪

用两段等长的数值样本测量相对延迟。A 是默认参考信号，读数为正表示 B 比 A 晚。图上方显示时差帧数。下方每一列是一个候选延迟的相关系数，中间是零延迟，右侧为正。向下的柱表示负相关，圆点标出绝对值最大的候选位置。打开「交换参考与待测」会交换 A 与 B 的角色。「网格」只改变当前视图。

默认样本在头两帧之后满足 `B[i + 2] = 1 − 2 × A[i]`。因此在 +2 帧对齐时，去掉各自均值后，B 恰好等于 A 的 −2 倍。相关系数为 −1，表示两路反相。在 48000 Hz 下，时差是 `2 × 1000000 / 48000 ≈ 41.67` 微秒。将采样率改为 96000 Hz，帧数不变，时差减半。

## 接入和限制

- `ember.xcorr` 是 Zig 纯计算库。调用 `ember_xcorr(x, y, n, radius, curve)` 时，x 和 y 各提供 n 个连续的 f64 样本，每个样本绝对值不超过 32768。n 为 8 到 512，radius 为 0 到 n 的一半向下取整。调用者另提供至少 `2 × radius + 1` 个可写 f64 槽位。指针互不重叠，调用结束后不保留。
- 每个整数延迟只取实际重叠的样本，分别减去这段重叠内的均值，再计算两路点积并除以两路各自的向量长度。常数窗口没有可定义的相关系数，库在该位置写 2。返回峰的数组下标，减去半径得到带符号帧数。绝对值在 10⁻¹² 以内视为并列，优先离零最近的位置，再取较小的延迟。没有可用窗口时返回 −1。
- `ember.align` 声明 `requires` 和 `link`。合成字段 a、b 可通过 JSON 数组或 CUT 修改。改变长度时把两路放在同一次提交。radius 最多 64，计算时还受样本数一半的限制。rateHz 是这两路原始样本的采样率。输入来自数组，插件不采集声音，也不做音频重采样。
- 唯一投影 `ember.delay` 公开 reference、实际 radius、curve 及 valid。curve 从负半径到正半径排列，无效位置用布尔值 false，与数值 0 分开处理。若 valid 为 true，则另有 lag、microseconds、coefficient 和 inverted。valid 表示可计算相关系数。噪声和重复图样也可能有多个接近的峰，使用前应检查整条曲线。

## 用冻结的公开 SDK 复测

在本目录把 KIT 指向含 SDK、SDK 压缩包和应用的发行目录，把 SERVICES 指向预编服务目录。使用 Zig 0.17.1 和 Python 3.9 以上。以下命令沿用托管任务提供的临时目录和证据目录。构建输出目录应未存在。

```sh
deliver="$CUTRANS_SCRATCH_DIR/Deliver"
python3 -B build.py "$KIT/SDK" "$deliver"
python3 -B verify.py "$KIT" "$deliver" "$SERVICES" "$CUTRANS_PROOF_DIR"
```

build.py 打一次 portable64 库，分别打包四个目标的合成，再用 SDK 的 bundle.py 建立和提取分发目录。检查两个包合计只有五个内容对象，并核对四处提取的公共库 CTI 与位码 SHA-256。verify.py 只在 macOS ARM64 运行，先用独立公式核对曲线，再在签名应用的离屏桌面里实际操作控件、通过附着的 MCP 修改参数，撤销、重做、保存后分别重开桌面和独立 MCP。报告保留为 report.json 和两张截图。

来宾机器只需带上 guest.py、对应目标子目录和该平台的无头程序及运行组件。以 Linux ARM64 为例，HOST 是程序路径，deliver 是包含 aarch64-linux-gnu 子目录的目录。

```sh
python3 -B guest.py "$HOST" "$deliver/aarch64-linux-gnu"
```

脚本在临时空用户下顺序安装库和合成，创建合成，交换参考路并撤销。三次观察的 lag 应依次为 2、−2、2，coefficient 都应在 −1 的 10⁻¹² 以内。其他目标要分别在对应系统运行，交叉打包本身只验证分发产物。
