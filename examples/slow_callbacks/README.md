# 三位独立作者的慢插件联测

这四个包在构建 79 冻结后，由三位未读宿主源码的作者分别用发行 SDK 开发。每位作者只拿到公开目录和可运行程序。安装这些包时请使用测试环境。里面的等待、计时和反复计算用于验证编辑过程，日常插件不需要这些步骤。

| 作者的工具 | 插件耗时的位置 | 必须同时成立的结果 |
| --- | --- | --- |
| [琥珀串样](amber/README.md) | 三珠样品的画布绘制等待五秒 | 改为七珠后旧图失效，其他样品的有效观察号仍可用。切走后旧图不能覆盖新图 |
| [亚麻整经单](flax/README.md) | 估算织物经线裁长，用等待和单核反复运算两种方式测量 | 整表倒序后仍按稳定键更新。输入长度被改过的那件拒绝旧估算，另一件正常提交 |
| [晶体环带切片仪](quartz/README.md) | 从晶体切片反查生长记录的时间 | 环带数和显色不影响跳转。加速系数改变时旧跳转不能写入历史，重新定位与实际采样一致 |

**一起测。** [联合脚本](../../tests/system/authors/slow_authors.py)用同一套公开 SDK 重编三人的四个包，从空配置安装。五个独立的附着客户端进入同一窗口所在的空间。前三个分别启动单核运算、画布绘制和定位。收到三个真实入口的时间标记后，第四个修改作品，第五个逐笔读回。与此同时窗口修改显色参数。所有读回应早于三个回调的退出时间。最后重开磁盘环境核对修订和四份合成。

**复测。** 按[开发任务规则](../../AGENTS.md)先登记一个新任务。在仓库根运行下列命令，将任务名换成自己的。三个子目录的 README 记录了首次盲开发条件。下列命令统一使用构建 116 的 SDK 和程序。

```sh
sdk="$PWD/out/releases/Cutrans 0.49 · 构建 116/SDK"
python3 -B tools/dev_task.py run 任务名 -- python3 -B tests/system/authors/slow_authors.py "$sdk"
python3 -B tools/dev_task.py run 任务名 -- python3 -B examples/slow_callbacks/amber/check.py "$sdk" --theme dark
python3 -B tools/dev_task.py run 任务名 -- python3 -B examples/slow_callbacks/amber/check.py "$sdk" --theme light
python3 -B tools/dev_task.py run 任务名 -- python3 -B examples/slow_callbacks/flax/check.py "$sdk" --cpu
python3 -B tools/dev_task.py run 任务名 -- python3 -B examples/slow_callbacks/flax/check.py "$sdk"
python3 -B tools/dev_task.py run 任务名 -- python3 -B examples/slow_callbacks/quartz/probe.py "$sdk"
```

**如何读证据。** `together.json` 的 checked 每一行同时记录系统时间和单调时间，单位为纳秒。第一行在写入前，后四行依次是在读回织物长度、珠数、环带数和 GUI 的显色参数后。比较回调起止时按它自己的时钟取对应列。不能跨时钟相减。threadNs 是估算线程实际消耗的 CPU 时间。脚本为窗口预留的等待时间不能当作响应延迟。每次 GUI 复验都是实际 NanoUI 离屏窗口和控件事件。
