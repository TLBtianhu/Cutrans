# 独立作者试验 · 双色织样

只拿公开 SDK 设计四个插件。联调前将所有清单和 Zig 源文件的 SHA-256 记在 [source.sha256](source.sha256)。[verify.py](verify.py) 先核对此清单，再用 SDK 打包。联调只用同批应用、服务包与索引，在空用户中安装。

`textile.contract` 声明 `textile.grid`，入口为 `weave_grid(*ct.CT, ct.Value, ct.Value) callconv(.c) ct.Value`。第一个值是请求，`offset` 为从 0 到 23 的起织列。第二个值是提供者自己的参数。返回对象的 `grid` 为从左上开始、逐行排列的 576 个字符，1 表示经线在上，0 表示纬线在上。`setting` 为本次采用的整数参数。

- `textile.twill` 用浮长 `floatLength` 控制经纬交替的跨度，镜像半行得到人字斜纹。
- `textile.cell` 从起织列的一个点开始，在 24 列的环上演算规则 30 的细胞自动机，从第 `generation` 代起连续取 24 行。
- `textile.swatch` 的后台动作只选用约定中的入口。采纳后保存交织点、起织列、提供者名称和实际参数。渲染只读取交织点和配色开关，因此卸载生成器后仍可查看织样。

在仓库根目录，以已登记且可写的任务名代入下方命令。

```sh
python3 -B tools/dev_task.py run "$task" -- python3 -B tests/authors/choice_domain/verify.py "$release"
```

`release` 指向包含 SDK、Plugins 与应用的冻结目录。脚本通过桌面离屏窗口提交第 15 亿代的织样，用附加的 MCP 连接确认进度已上升，再在新草稿把第 17 代改为人字斜纹、浮长 4 并提交。此时第一个任务仍须在执行。两份提案分别采纳，检查写入冲突与撤销。另从 MCP 改变参数和起织位置再次生成。独立 Python 算法用逐点邻域查表及周期跳转核对细胞图案，用条带镜像核对斜纹，检查全部 576 个交织点和 RGBA 像素。卸载两个生成器后再用新进程重开。

`$CUTRANS_PROOF_DIR/result.json` 记录源文件和 CTI 摘要、消费者安装摘要、在途进度、表单参数、拒绝原因、修订、像素摘要和环境依赖。同目录的 cell.png 和 twill.png 是参数表，first.png 和 second.png 是两次采纳结果，reopened.png 是移除生成器后的画面。
