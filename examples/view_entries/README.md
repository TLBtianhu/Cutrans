# 六个独立开发练习 · Cutrans 0.46

六位新作者分别拿到冻结的公开 SDK、签名程序和入口所需的已编译包。作者独立选择数据模型、编辑器和测试输入，未提供宿主源码及原编辑器实现。构建 101 冻结后开始开发，构建 102 修正了切换目标时的并发错误。两版 SDK 压缩包相同。下表保留构建 102 的实测记录。复验命令使用当前源码与构建 109。

| 例子 | 主要检查 | 入口 | 本机记录 |
| --- | --- | --- | --- |
| [观星台](orbit/README.md) | 同一场景的前后视角，透视射线、遮挡、拖动和撤销 | [check.py](orbit/check.py) | orbit.json |
| [河曲](river/README.md) | 两条进入路径、坐标变换、原位返回和反查 | [verify.py](river/verify.py) | river.json |
| [平面与立面](twin/README.md) | 两个编辑器共用范围，工具分别保存，卸载后仍能修改另一面 | [replay.py](twin/replay.py) | twin.json |
| [频谱](spectrum/README.md) | 对数横轴、宽窄窗口、离线改文本、移除编辑器后重复求值 | [verify.py](spectrum/verify.py) | spectrum.json |
| [织机](untimed/README.md) | 无时间字段，翻转和转置后仍能改中同一个挂钩 | [verify.py](untimed/verify.py) | untimed.json |
| [断层](fault/README.md) | 并发提交、拖动中强退、改指和缺件后恢复 | [check.py](fault/check.py) | fault.json |

## 重跑

从仓库根运行。每次换一个新的任务名。脚本在临时空用户里创建插件和作品，签名桌面用 NanoUI 离屏窗口及真实控件事件。每个脚本只接收同批发行目录。单项检查时，把循环中的列表换成一项即可。

```sh
d="$PWD/out/releases/Cutrans 0.46 · 构建 109"
task="entries-$(date +%s)"
python3 -B tools/dev_task.py start "$task"
python3 -B tools/dev_task.py run "$task" -- /bin/sh -ec '
  for script in orbit/check river/verify twin/replay spectrum/verify untimed/verify fault/check
  do
    python3 -B "examples/view_entries/$script.py" "$1"
  done
' check "$d"
python3 -B tools/dev_task.py audit "$task"
```

先看各脚本的退出码和 proof，确认改动、记录及进程状态后，按 [AGENTS.md](../../AGENTS.md) 用实际验收命令完成任务。开发时的恢复入口、坐标单位和缺件处理见作者补充。
