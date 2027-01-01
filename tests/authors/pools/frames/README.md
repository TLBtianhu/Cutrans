# 棱镜拼图

`prism.layers` 使用 ABI 46，发布 `ct.layers` 投影并提供图像播放器。默认三层用互补的 32×32 像素方格遮罩。原色层和同色层指向同一份 RGBA8 像素，负片层复制后反转 RGB。单选一层可看到其余位置透明。选定子区域时，坐标沿用完整画布的原点。

## 复验

在仓库根运行。将 `d` 指向含 SDK、Plugins 和 Cutrans 0.46.app 的冻结目录，`task` 指向已注册的托管任务。

```sh
python3 -B tools/dev_task.py run "$task" -- python3 -B tests/authors/pools/frames/verify.py --release "$d"
```

脚本只用发行 SDK 打包，只安装已编译的 GUI、MCP、依赖、ct.layers 和本包。临时用户、合成和 CTI 在任务的 scratch 内退出即清理。证据目录保留 `report.json` 和舞台、任务页、清理后、返回舞台的四张截图。测试使用 macOS 应用和 POSIX 接口，未验证其他平台。

- `mcp.resources` 中，两次共享借用分别用 `memory.hold` 取得独立持有权。第二条 MCP 连接在借用中清理，再于两次借用归还后清理。插件用 `memory.give` 交还原分配，最后一个读者用完才 `drop`。各阶段由测试进程的 `PRISM_*` 环境变量启用，插件向标准错误输出到达信号，脚本取样后在 scratch 内创建放行文件。未设置时直接计算。
- `mcp.outputPairs` 对比同尺寸、同样两张遮罩的两层请求。`stats.bytes` 按交付字段累计，别名也会计入。判断实际新增的输出分配应查看 `cache.outputBytes` 差值。257×163 的 RGBA8 内容长 167,564 字节，本机显式复制多占 180,224 字节。用内容长度等待分配计数相等会超时。独立读者数量无法从 `detached.bytes` 推断，所以首个读者退出后还要实际复读整块像素。
- `mcp.frames` 用三个帧号复看一张原图，先释放两个编号，仍能从裁框编号取回全幅，最后释放时原图计量归零。`mcp.renders` 和 `mcp.zeroBudget` 另查按键、区域、重新构造、复用和零预算。Python 根据全局像素坐标独立算出预期 RGBA，逐字节比较。
- `gui` 记录签名桌面在离屏窗口重开同一环境后，实际显示的舞台原图。附加连接通过 `frame.watch` 登记并保存帧号，脚本在任务页点击「清理闲置」，再复看并逐像素核对。比对对象是窗口持有的原图，截图用于检查控件与布局。报告中的 RSS 是对应时刻的进程常驻内存，包含宿主和运行组件。
