# 0.46 的 Linux 无窗口宿主验收

需要 Apple Silicon Mac、系统命令行开发工具、Python 3.9 以上和 Zig 0.17.1。ARM64 直接在 Linux 虚拟机内运行。x86_64 另需本机已安装的 Rosetta for Linux。此时用户进程看到 x86_64，内核仍为 ARM64，不能据此推断 x86_64 实机性能。

准备阶段在 Mac 下载并按 SHA-256 核对 [Debian 内核](https://deb.debian.org/debian/dists/trixie/main/installer-arm64/20250803+deb13u8/images/SHA256SUMS)、[ARM64 依赖](../../../tools/build/portable/debian-arm64.txt)和 [x86_64 依赖](../../../tools/build/portable/debian-amd64.txt)。包只在任务目录中展开。虚拟机使用两个虚拟 CPU、2 GiB 内存和一次性内存文件系统。没有网卡、持久磁盘或 Mac 工作目录挂载。启动后从 Linux 的 `/sys/class/net` 核对只有回环接口 `lo`。x86_64 额外挂载只读 Rosetta 翻译服务。

## 完整跑一次

以下命令从仓库根运行。每次新开任务用未占用的名字。若已有本轮生成的 Linux 运行库压缩包，可直接把最后两条测试命令中的路径换成这两份压缩包，省去重建运行库。用冻结的 SDK 时，令 `sdk` 指向已解压且含 `pack.py` 的目录。

```sh
python3 -B tools/dev_task.py list
python3 -B tools/dev_task.py space
python3 -B tools/dev_task.py start guest-check
python3 -B tools/dev_task.py run guest-check -- bash -ec '
  d="$CUTRANS_SCRATCH_DIR"
  sdk="$PWD/out/releases/Cutrans 0.46 · 构建 109/SDK"
  python3 -B tools/build/portable/linux.py --arch aarch64
  python3 -B tools/build/portable/linux.py --arch x86_64
  python3 -B "$sdk/pack.py" "$sdk/example/demo.scale" "$d/demo.scale.cti" --target portable64
  python3 -B tests/integration/guest/headless.py --sdk "$sdk" --arch aarch64 --scale "$d/demo.scale.cti" "$d/linux-llvm.zip"
  python3 -B tests/integration/guest/headless.py --sdk "$sdk" --arch x86_64 --scale "$d/demo.scale.cti" "$d/linux-llvm-x86_64.zip"
'
python3 -B tools/dev_task.py audit guest-check
```

`headless.py` 从 `src/host/main.zig` 编译 Linux GNU 目标，也可用 `--host` 指定已编译的宿主。两组共用一个 `demo.scale.cti`。调用它的 `demo.dial` 通过 SDK 按各自目标独立打包。两次均用 SDK 的 `bundle.py` 检查包内位码所属平台，建立索引，按调用方提取依赖，核对提取的两件套与输入逐字节一致。来宾里没有编译器命令、开发头文件或插件源码，宿主调用随附的 LLVM 和 LLD 运行库。

1. 首个进程以空用户启动，安装两个包，创建环境和刻度盘。初始、修改、撤销、重做的百分比读数依次为 25、60、25、60。检查 `env.flush` 已保存修订 4。
2. 第二个进程保留缓存重开，再以百分比和小数各取一次，分别应为 60 和 0.6。核对两次进程之间的动态库文件数量及文件号，单个动态库应保持原文件号。
3. 只移除该临时用户缓存中生成的 `.so`，第三个进程重开，复核重建数量、读数、修订和完整状态。每个目标共检查 21 条回复。

两份 `headless-架构.json` 在任务的 proof 目录中。比较 `sha256` 下的 `/demo.scale.cti` 和 `bitcodeSha256` 下的 `demo.scale` 应完全相同，`demo.dial` 分目标不同。原始回包和标准错误保存在 scratch，统一收尾时回收。此处只测 `run --isolated`，未测 Linux 桌面、MCP、音频设备或重启虚拟机后的持久化。

## 独立作者的时差仪

使用[作者提供的交付脚本](../../../examples/zig_plugins/ember/build.py)生成两件套。如已有作者原件，将下面的 `--delivery` 指向原交付目录，跳过 build.py。运行库使用上一步的两个压缩包。

```sh
python3 -B tools/dev_task.py run guest-check -- bash -ec '
  d="$CUTRANS_SCRATCH_DIR"
  sdk="$PWD/out/releases/Cutrans 0.46 · 构建 109/SDK"
  python3 -B examples/zig_plugins/ember/build.py "$sdk" "$d/Deliver"
  python3 -B tests/integration/guest/ember.py --sdk "$sdk" --delivery "$d/Deliver" --arch aarch64 "$d/linux-llvm.zip"
  python3 -B tests/integration/guest/ember.py --sdk "$sdk" --delivery "$d/Deliver" --arch x86_64 "$d/linux-llvm-x86_64.zip"
'
```

先与 `Deliver/hashes.json` 核对每个 CTI 和其中 LLVM 位码的摘要。第一个进程执行[作者原样给出的九条请求](../../../examples/zig_plugins/ember/guest.py)。第二和第三个进程沿用已安装包，分别在保留缓存和删除缓存后重放余下七条。这里每次都用 `blank` 新建空空间。核对三次进程中对应回包完全相同。持久化重开由上面的刻度盘用例验证。

在修订 1、2、3，A 路作为参考、交换两路、撤销后时差依次为 +2、−2、+2 个采样点。采样率 48 kHz 下，两个采样点约为 41.67 µs。峰值相关系数是 −1，表示两路在对齐后的重叠区间极性相反。脚本从清单取得两组原始样本，在 −6 到 +6 个采样点的每个偏移处分别减去重叠区间均值，再求归一化相关系数。每个架构检查 3 × 13 个值，绝对误差上限为 10⁻¹²，见 `ember-架构.json` 的 `maxCurveError`。

复用此测试时可调用 `headless.run_pair`。由 prepare 返回库和调用方的两个 CTI 路径，由 requests 在测试目录写 `cold.jsonl`、`reopen.jsonl` 并返回各自的请求数。第一次运行的前两条为按依赖次序安装两个包。verify 接收按进程顺序收集的所有回复和上述两个计数，返回含 readings 的简短结果。测试入口统一核对安装目标、进程退出状态、缓存保留与重建，以及两次重放的结果。

## 只运行一个 Linux 程序

`run.py` 以 `/` 为工作目录运行 `/probe`，保留被测程序的标准输出、错误输出和退出码。可重复传 `--file 本地文件=/来宾路径` 提供数据或动态库，`--stdin` 指定标准输入，`--kernel` 可指向已下载且符合相同摘要的内核。首次运行使用默认下载路径，后续复用任务内已核对的内核。报告若包含程序输出，只保留每路前 8192 字节的文本和全量摘要。

```sh
python3 -B tools/dev_task.py run guest-check -- bash -ec '
  d="$CUTRANS_SCRATCH_DIR"
  printf "13\n" > "$d/a.txt"
  printf "29\n" > "$d/b.txt"
  for arch in aarch64 x86_64
  do
    zig cc -target "$arch-linux-musl" -Os -static -s tests/integration/guest/probe.c -o "$d/probe-$arch.out"
    python3 -B tests/integration/guest/run.py --report "$arch.json" --file "$d/a.txt=/nested/a.txt" --stdin "$d/b.txt" "$d/probe-$arch.out" /nested/a.txt 0
  done
'
```

应看到 Linux 内核和程序架构、实际 PID 以及 `sum=42`。主代理在真实主工程验收合并后统一回收任务。
