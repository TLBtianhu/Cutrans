# 同一份 portable64 位码在两种系统上运行

这个试验在 Mac 上用指定 SDK 打一次便携包，解出一次位码。macOS 进程和隔离的 [Linux 来宾](../guest/README.md)分别读这份位码，用各自的 Cutrans LLVM 运行组件检查、优化、生成目标文件、链接和装入。Linux 来宾收到的是原始位码和用于对照的其他文件，来宾内没有 SDK、编译器命令或插件源码。报告会核对来宾接收的位码摘要以及执行时的字节数。

这里直接测计算库。完整宿主安装、依赖、交互、重开和缓存重建见[无窗口验收](../guest/README.md)。这两项都不能说明 Linux GUI、音频设备或商业发行包已可用。

## 在 Apple Silicon 上复测

需要 Zig 0.17.1、Python 3.9 以上、macOS 命令行开发工具和可用的系统虚拟化服务。可选的 x86_64 测试还需已安装的 Rosetta for Linux。虚拟机内核始终为 ARM64，翻译结果单列，不能用来估计原生 x86_64 机器的速度。

先在仓库根运行下列命令。复测已冻结版本时，把 `sdk` 指向含 `pack.py` 的独立 SDK，`mac` 指向配套的 `libcutrans-llvm.dylib`。也可将 `--mac` 指向同一批 `compiler.zip`。若已有 Linux 运行组件压缩包，直接传给 `--linux` 和 `--x86`。源码重新构建的步骤会下载并逐个核对 [ARM64](../../../tools/build/portable/debian-arm64.txt) 和 [x86_64](../../../tools/build/portable/debian-amd64.txt) 的 GNU/Linux 开发包及运行库，暂存于托管任务。系统中不安装这些包。

```sh
python3 -B tools/dev_task.py list
python3 -B tools/dev_task.py space
python3 -B tools/dev_task.py start verify-portable
python3 -B tools/dev_task.py run verify-portable -- bash -ec '
    d="$CUTRANS_SCRATCH_DIR"
    release="$PWD/out/releases/Cutrans 0.49 · 构建 116"
    sdk="$release/SDK"
    mac="$release/Runtime/libcutrans-llvm.dylib"
    python3 -B tools/build/portable/linux.py
    python3 -B tools/build/portable/linux.py --arch x86_64
    common=(--sdk "$sdk" --mac "$mac" --linux "$d/linux-llvm.zip" --x86 "$d/linux-llvm-x86_64.zip" --boot-controls)
    python3 -B tests/integration/cross/run.py "${common[@]}" --archive "$release/Plugins/ct.pan.cti"
    python3 -B tests/integration/cross/run.py "${common[@]}" --source tests/integration/packages/portable --workload tests/integration/cross/gain.c --atol 0 --report cross-gain.json
    python3 -B tests/integration/cross/proof.py --release "$release"
'
python3 -B tools/dev_task.py audit verify-portable
```

只测 ARM64 就省掉第二条 Linux 构建命令和 `--x86` 及其参数。新作者可替换 `--source` 和 `--workload`。前者为含 `plugin.zig` 的独立纯计算库目录，后者为使用 [bench.h](bench.h) 的 C 测试文件。若已有待交付的 .cti，传 `--archive` 会强制新打包结果和它逐字节一致。该参数不会略过源码复验。

1. `verify` 通过 `symbol` 取三个句柄上的同名导出，检查边界条件和已知输入的预期结果。按 portable、target、direct 的顺序把三组等长的数值以二进制 double 写入 `samples`。应按相同顺序写全体结果。驱动会逐项比较每条路线与原生 Zig 的差异，再将每个平台的便携结果与首次 macOS 结果比较。浮点绝对误差上限由 `--atol` 设置，默认 2 × 10⁻¹²。
2. `verify` 返回的每个测试用例给出不含空格的名字和每批调用次数。数组末项为 `{0}`。在 `batch` 中按相同次数、相同输入调用指定实现。准备数据、解析函数和独立校验都应放在计时段以外。
3. 同一份 Zig 源码须能通过各平台的独立打包和直接编译。新作者只交自己的代码与输入输出约定。集成方在仓库内运行这里的脚本，不需要把宿主源码交给作者。

## 读报告

`cross-pan.json` 和 `cross-gain.json` 位于任务的 proof 目录。第一个测试来自真实声像库。校验覆盖单声道、立体声和 8、128、1024 路布局，逐一比较扬声器坐标、权重和总功率。两个声道使用等功率分配，其余布局用固定坐标，参考计算独立于被测库。GNU/Linux 额外从加载后的 ELF 动态段读取 `DT_NEEDED`，验证声像库自身声明了数学库 `libm.so.6`。第二个测试检查浮点增益、数组两侧保护值、向量尾部和平方根。计时的增益为 0.5 和 2 交替，保证不同批次反复使用相同数据。

完成两组试验后，`proof.py` 会按每批原始时间重算统计表，核对来宾输入摘要、当前驱动和算法源码、交付目录中的打包脚本、声像包和运行库。它只复核已有记录，不会重新运行虚拟机。任务回收后可用 `python3 -B tests/integration/cross/proof.py --proof .local/task-records/verify-portable/proof` 复看。仅做自定义用例时，直接阅读对应的 JSON 即可。

如需排除来宾启动和退出对 Mac 样本的影响，可把 `common` 改为 `(--sdk "$sdk" --mac "$mac" --mac-only --repeats 16 --quiet-below 30)`，分别指定 `--report cross-pan-mac.json` 和 `--report cross-gain-mac.json`，保留原来的跨端报告。`--quiet-below 30` 在每轮之前等到连续 250 ms 的平均 CPU 忙碌率低于 30%，且这段时间的两端都没看到编译器。开始后若负载回升，仍保留这一轮。增益库另外在计时结束后使用 `otool` 读取最后一轮实际装入的三份 Mac 动态库，`lastGainLoop` 存放各自的文件摘要和增益循环指令。

- `portable` 为所有目的地共用的同一份便携位码。`target` 为同一 SDK 按该平台生成的普通位码。二者都由该平台的 Cutrans 运行组件在进程内完成本地编译。`direct` 为同一 Zig 源码用 `zig build-lib -dynamic -O ReleaseFast -fllvm` 直接编成的目标平台动态库，使用该目标默认 CPU 基线。三种运行路径都通过解析一次的函数指针计时。SDK 生成位码和直接编译动态库是作者端工作，未计入使用者的首次加载。
- `backendLoadNs` 计到 LLVM 运行组件加载并完成机器识别。`cold` 分别记录检查位码、生成本机对象、链接和加载动态库的纳秒数。计时从已经读到位码后开始，不含解包、虚拟机启动或 C 驱动编译。每次新进程交替决定哪一份位码先编译。两边的第一个库都要独立承担初始化开销。`directLoadNs` 仅记录成品动态库的加载，不能和总编译时间直接相比。
- `--boot-controls` 只改变 ARM64 Linux 的试验顺序。全新内核的随机源可能尚未就绪。正常轮先探测再等到可读，将等待单列在 `kernelRandom.prewaitNs`。另启两台新来宾，交换首个库且不提前等随机源，结果放在 `bootControls`，保留可能延长的首次链接时间。省略该参数时，所有轮都直接加载且不另做对照。
- 每个进程预热一次，再把三种实现的六种顺序各跑两次。默认四个进程，每个用例每种实现共 48 批。每批总纳秒数除以调用次数，得到 `nsPerCall`。P95 为由小到大第 ⌈0.95 × 批数⌉ 个批均值，不能当作逐次调用的尾延迟。`millionCallsPerSec` 按每次调用耗时的中位数换算。`portableOverDirect` 和 `portableOverTarget` 按同轮的耗时相除后再统计，比值大于 1 表示便携路线本轮更慢。
- `maxAbsDiffFromDirect` 记录同一进程内两条位码路线各自与原生 Zig 的最大绝对误差。`maxAbsDiffFromFirstMac` 只比较各自便携路线与首次 Mac 的逐项差值。三组输出各有摘要。如果两系统的三角函数在末位不同，摘要也会不同。
- `hostBusyPercent` 用本轮启动前后 macOS 所有逻辑核心的忙碌时钟数除以总时钟数计算，包含测试本身，Linux 轮还包含来宾组装、启动和退出。`hostLoadBefore` 是启动前一分钟、五分钟、十五分钟的系统平均负载。另在启动前和返回后数一次编译器进程。短时间的负载变化可能没有被这两个采样点捕捉到。
- x86_64 Linux 的 C 驱动单独使用 `-fno-zero-initialized-in-bss`。一次排查中带有纯零初始化数据段的驱动在 Rosetta 下进入 main 前退出 139，改为把零初值放进文件后可运行。此选项不改变 LLVM 组件、位码或原生 Zig 计算库。
