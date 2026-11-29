# 2026-11-27 夜间推进：vne 测试根、登记边界回归、NanoUI v0.14.12 对齐

用户睡前的要求：“看一下现在上游 nanoui 情况然后继续推进，定一个长一点的目标”。Claude 自定的夜间目标：先清掉 2026-11-12 接续顺序里不需要用户裁决的两项（vne 测试根、`verify-resource-registration` 的受管根回归），再评估上游 NanoUI，值得就在**独立分支**上完成同步和全部无头验证，不合并、不推送，早上交给用户决定。

## 一、vne 测试根（接续顺序第 2 步，已在 master 提交 `5bb14929`）

- `vne/root.zig` 末尾加 `test { _ = …; }` 引用全部 31 个模块；`build.zig` 用一条 `test_support.addModule(b, test_step, vne)` 取代原来逐文件挂的 4 条 `addSource`。
- 被发现的测试数：0 → 75，75/75 通过。
- 暴露的问题都在测试侧，产品代码未改：
  - 编译腐化 2 处：`library.zig` 的 `[_]u8{7}**32` 改为 `@splat(7)`；`playback.zig` 测试字面量缺 `offer_count`/`underflow_count`/`present_count`。
  - 陈旧断言 4 处：`runtime_pack` 两个漂移测试（同长度改写只会触发哈希不符，现在两条分支都测）；`environment` 测试未按 Windows 规范路径（小写化）比较；`install_layout` 测试仍期待 `app/` 无 context 时报错，但 2026-11-10 起内嵌 installed context 会接住。
- 教训（与 2026-11-12 `verify-assets` 同类）：从未运行的测试不是证据；模块根不引用就等于没有测试。

## 二、受管根拒绝登记的回归（已在 master 提交 `39fc68d0`）

- 根因：2026-11-10 引入内嵌 run context 后，`environment.load` 对几乎任何目录都能成功（回落到 exe 内嵌副本）。`runtime/source_boundary.zig` 向上找产品根时，第一个尝试的目录就“像”产品根，于是停在那里，真正的产品根（含 `cutrans.exe`）没有被保护。
- 修法：`vne/environment.zig` 拆出 `loadDeclared`（只认磁盘上的 context 文件，不用内嵌副本），向上扫描改用它；installed 的 `app/` 分支仍用 `load`。新增单元测试“declared-only load 永远不用内嵌 context”。`tools/verify_resource_registration.py` 的探针失败信息现在会报出是哪条路径没被拒绝。
- 验证：`verify-resource-registration` 11 项通过；`verify-local-sources`、`verify-resource-operations`、`verify-resource-versions`、`verify-isolation` 通过。2026-11-12 记录的“该边界当前不能视为成立”自此恢复成立。

## 三、上游 NanoUI 现状（2026-11-27 查看）

- 官方 `justrach/nanoui` 最新发布 `v0.14.12`（2026-11-26，annotated tag `562b0da` → commit `36a9f21`，即当时的 main），距我们的 `v0.14.0` 共 227 个提交。
- 与 Cutrans 相关的变化：CJK 断行修复、D3D11 与 CPU 对齐（#253）、右键按下、GDI 字形修复、topmost 样式修复、kit 里可组合的原生时间线行、`kit.picker`、`Div.occlude()`、dock 最小面板、笔输入、a11y 角色、任务对话框、D3D11 着色器缓存、UTF-8 文本编辑偏移、IME composition 测试、EDR/scRGB、`Texture.encoding`。
- 仍然缺：flex-wrap、text-align、百分比尺寸、canvas path API。这些依旧是候选的上游 PR（优先级见 [App／插件界面模型](2026-11-12-app-plugin-ui-model.md) 末尾）。
- 4 个本地补丁（`ui.d3d11` 导出、`window_maximize`、`on_present`、`kv`）**上游都没有吸收**。上游 `ui.zig` 多了 `d3d11Device`/`d3d11DeviceGeneration`，但没有导出渲染器模块，所以补丁 1 仍需要。

## 四、NanoUI v0.14.12 同步（分支 `nanoui-v0.14.12`，提交 `0f33194c`，未合并、未推送）

做法：
1. 下载官方 `v0.14.0` 源码包，确认 2026-11-10 的 vendored 树与它只差 VENDOR.md 列出的 6 个文件（provenance 干净）。
2. 用这 6 个文件对 `v0.14.0` 的 diff 作为补丁，套到 `v0.14.12` 上（按 commit 的 codeload 包，SHA-256 `60e9319b…`，和沿用的 v0.14.0 记录同一种 URL 形式）。
3. 只有 `surface_gpu.zig` 的 `paint()` 一处需要手改：上游现在第一帧先走画布（GDI），紧接着用同一帧建 GPU 并 present。所以 `on_present` 有三个触发点：GPU 直绘成功、画布像素经交换链 present 成功、GDI 首帧之后那次 GPU present 成功。GDI 本身仍不触发。
4. Cutrans 侧唯一的 API 破坏：`d3d11.Renderer.init` 需要传着色器缓存目录。资源库的离屏对账传 `null`（不留缓存）。
5. VENDOR.json／VENDOR.md／`dependencies.lock.json` 有意识地更新（604 个文件，`87cb74ee…`），`dependency_audit.py --record` 之后普通模式复核通过；`docs/development/building.md` 的版本行同步更新。
6. 被补丁的 6 个文件都在 600 行以内（`window.zig` 593 行）。

新发现的边界（**未改，只记录**）：活动窗口会把 D3D11 着色器字节码缓存写进 `%LOCALAPPDATA%\Cutrans`，旁边是 v0.14.0 就已存在的字体索引缓存。两者都是 Cutrans 数据根以外的缓存，与 `kv=false` 想守住的原则同类。是否给 NanoUI 加一个“缓存根由宿主给定”的选项（可以作为上游 PR），待用户决定。

验证（分支 `0f33194c`，本机无头，均为隐藏窗口）：

- `build`：第二次退出 0（第一次是 Zig loader 间歇异常），修 `Renderer.init(null)` 后再无编译错误。
- `build test`：退出 0（`developer-32455983e110/`，日志无失败标记）。
- `build test-nanoui`：退出 0（`developer-e4ef180ab3d8/`），构建运行器仍照旧标出一个 test.exe；该二进制单独运行 **731 pass / 30 skip / 0 fail**（v0.14.0 时为 585/21/0）。
- `test-nanoui-desktop`、`test-nanoui-library`、`verify-nanoui-chrome`：退出 0，无被标的二进制。
- `verify-architecture`（layers=6、shell_runtime_leak=0）、`verify-static-runtime`、`verify-payload`、`verify-preview`（frames=2）、`verify-single-exe`、`verify-input`（events=50）、`verify-playback`（offers=4、underflow=0）、`verify-local-sources`、`verify-resource-registration`（checks=11）：全部通过。
- `verify-safe-exit`：第一次失败、之后连续两次通过。失败原因与 NanoUI 无关，是下一节的既有竞态。
- 这些都只证明“编译通过、无头回归不退化”。v0.14.12 下的真实窗口外观、首帧 GDI→GPU 的视觉衔接、chrome 拖拽／Snap、IME 均未验收。

## 五、作业页读取竞态（夜间验证中发现，已在 master 提交 `01ab48bd`）

- 现象：`verify-safe-exit` 的 wait 场景偶发 `CUTRANS_FRONT_END_FAIL JobsReadFailed`（在 `prepare_stop` 和一次被拒绝的导出之后）。
- 根因：`bootstrap/instance.zig` 的 `readJobs` 先查询长度，再拷贝。两次调用之间作业驱动线程可能推进某个作业（例如状态名从 `queued` 变成更长的名字，或者填进错误文本），页面变大，第二次调用就返回 `buffer_too_small`，于是失败。这是 2026-11-12 单进程化之后才有的：以前作业由 Host 进程推进，单进程后作业驱动是同进程的另一个线程。
- 修法：拷贝被拒时，按 native 回报的新长度重新分配再读，最多 4 次，长度必须单调增长，否则仍然失败；仍然不会返回半页。mock 与测试移到 `instance.zig` 和 `readJobs` 放在一起（`main.zig` 由 659 行降到 625 行），并新增测试“页面在查询与拷贝之间变大时重新读取”。
- 验证：`build test` 退出 0（第一次是 Zig “generating mingw DLL import .lib … Unexpected” 间歇异常，与 loader 异常同类，重试脚本原本没有匹配这种）；bootstrap 测试二进制单独运行 7/7，新测试 OK；`verify-safe-exit` 连续 3 次通过，`verify-jobs`（checks=8）、`verify-jobs-async`（checks=8、inconclusive=0）通过。
- 其它“先查长度再拷贝”的读取（文档／工作快照、来源读取、`exec` 的文档读取）读的都是只由调用线程修改的状态，没有同样的竞态。这是按当前线程归属作出的判断，没有专门测试；以后如果有第二个线程会改它们，就要按同样方式处理。

## 六、明确未做

- 没有设计 token 重构：现有数值本身不成刻度，归并需要看图对比，还牵涉到是否引入离屏预览，需要用户先决定。
- 真实 GUI 外观、IME、拖拽／resize／Snap、安装均未验收（规则禁止截图和真实输入）。
- 没有推送；`nanoui-v0.14.12` 分支没有合并进 master。

## 七、追记：合并进 master（2026-11-28）

本节只追加；第四节和第六节里“未合并、未推送”的说法以本节为准。

- 用户指示“合并 nanoui-v0.14.12 分支到 master”。用户是否已经自己打开窗口做过真实 GUI 检查，本记录不知道，因此**不**把它记为已验收。
- 合并提交 `c77a623c`（`--no-ff`，父提交 `94c63eed` 与 `0f33194c`），没有冲突。分支自身只改了 `third_party/nanoui/`、`dependencies.lock.json`、`apps/library/nanoui.zig` 和 `docs/development/building.md`。
- 合并后的复核（本机无头，隐藏窗口）：
  - `dependency_audit.py` 普通模式：`CUTRANS_DEPENDENCIES_OK sources=2`，nanoui 604 个文件 `87cb74ee…`，与分支记录一致。
  - `build test`：退出 0（`developer-ced78cc2313e/`）。构建运行器照旧标出一个 test.exe，单独运行 2/2 通过。
  - `test-nanoui`：退出 0（`developer-28b375612d75/`），日志 731 pass / 30 skip / 761 total。
  - `test-nanoui-desktop`、`test-nanoui-library`、`verify-nanoui-chrome`、`verify-architecture`（layers=6、shell_runtime_leak=0）、`verify-static-runtime`、`verify-payload`、`verify-preview`、`verify-single-exe`、`verify-input`（events=50）、`verify-playback`（offers=4、underflow=0）、`verify-local-sources`、`verify-resource-registration`（checks=11）、`verify-safe-exit`、`verify-jobs`、`verify-jobs-async`（checks=8、inconclusive=0）：全部退出 0，除 `test-nanoui` 外没有被标的二进制。
- 仍未验收：v0.14.12 下的真实窗口外观、首帧 GDI→GPU 衔接、chrome 拖拽／Snap、IME。着色器缓存和字体索引写在 `%LOCALAPPDATA%\Cutrans` 的边界随合并进入 master，仍未处理。
