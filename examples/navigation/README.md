# 用独立 SDK 验证编辑与定位

前四位作者在构建 98 冻结后拿到公开 SDK、签名程序和运行所需的服务包。每个人单独编写插件和复验程序。均未获得宿主或其他编辑器源码。构建 99 冻结后，另外两位作者加做了双色校样和转角展馆。修正嵌入画布和播放尺后的结果见交接。

|示例|验证问题|
|---|---|
|[釉色图谱与色卡](map/README.md)|不同编辑器对同一实例取不同的局部名。另一个观察者和同类型概览应各自保留原范围。|
|[校准信号、波形和秒尺](scope/README.md)|拖出边缘、跨连接接手、取消及卸载工具后，保留小数秒精度和原始 PCM。|
|[回声测绘](nav/README.md)|用两层圆的交点测试非时间位置、同一来源的不同引用、选解、无解及同步返回。|
|[潮汐织样](dense/README.md)|1,344 个对象按需分页、重叠命中、裁片回查、异端交接、撤销和重开。|
|[双色校样](pair/README.md)|同时改变两种不同类型的共享状态，核对另一视图保持独立。|
|[转角展馆](route/README.md)|只用字符串定位，从两扇不同的门走向同一个展厅。|

在仓库根登记独立任务后，分别运行每个目录的 verify.py，唯一必填参数是含 SDK、Plugins 和应用的发行目录。例子如下。

```sh
d="$PWD/out/releases/Cutrans 0.46 · 构建 109"
python3 -B tools/dev_task.py start author-check
for sample in map scope nav dense pair route; do
    python3 -B tools/dev_task.py run author-check -- python3 -B "examples/navigation/$sample/verify.py" "$d" || break
done
```

查看任务的 proof 目录与日志，确认每个脚本都成功退出。合入和回收按 [AGENTS.md](../../AGENTS.md) 操作。GUI 测试驱动签名应用中的 NanoUI 窗口，使用真实的编辑器渲染和指针事件。这里没有测实体鼠标、显示器色准或人手操作速度。
