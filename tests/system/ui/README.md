# 同一套 NanoUI 面板

[panels.json](panels.json) 给出音符、通道和字幕样式三组 Schema、初值和选区。[示例窗口](demo.zig) 每列都调用同一个 [Panel](../../../src/ui/panel.zig)。不写布局时，控件顺序来自运行时的字段顺序。需要专业界面时，给同一份数据加上 [layouts.json](layouts.json) 的节点，能切换到带分组、旋钮和动作的界面。两种布局共用[材质](../../../src/ui/theme.zig)、[数据绑定](../../../src/ui/bindings.zig)和提交路径。

在仓库根使用一个新任务名运行。以下命令需在 macOS 图形会话中执行。

```sh
python3 -B tools/dev_task.py list
python3 -B tools/dev_task.py space
python3 -B tools/dev_task.py start panels-check
python3 -B tools/dev_task.py run panels-check -- zig build --build-file tests/system/ui/build.zig -j2 install test --summary all
python3 -B tools/dev_task.py run panels-check -- .local/tasks/panels-check/build/bin/cutrans-panels --nanoui-hidden
python3 -B tools/dev_task.py run panels-check -- .local/tasks/panels-check/build/bin/cutrans-panels --layouts --nanoui-hidden
```

去掉 `--nanoui-hidden` 可以手动试用。窗口关闭后按仓库的[任务回收流程](../../../docs/开发任务与构建回收.md)收尾。隐藏窗口另用辅助功能的增量事件调整增益，确认实际窗口接收输入。

NanoUI Tester 将截图写进任务的验收目录。对照 `layouts.png` 和 `layouts-light.png` 可以检查深浅外观。测试会从按钮上下两侧各取一个像素，核对悬停时颜色变化、按下时上暗下亮。输入增益后切换窗口外观，`editing.png` 中应保留尚未提交的文字。`narrow.png` 是 348 点宽、1 倍缩放的侧栏，核对键盘焦点、双列旋钮的读数、单位和复位按钮。`inspectors.png`、`compact.png` 和 `groups.png` 用于检查自动表单及分组。

## 试用控件

- 按住 Shift 单击可增减选项。上下键切换列表行。列表标题右侧可上移、下移、添加和移除。新行由核心分配稳定键，移动多行只提交一笔。
- 「合成参数」只改合成本身。下方「所选项参数」或「批量编辑」单独处理选区。换选或取消选择后仍可编辑共用参数。
- 左右拖动数值或上下拖动旋钮，选中对象各自加相同偏移。Shift 把后续移动的灵敏度降到十分之一。单击数值后键入、按回车，把选中项一起改成输入值。复位优先使用中性值，其次才是默认值。
- 普通文本保留空格。按位置解释的数组通过 JSON 编辑。菜单支持方向键、回车和 Esc。点组名可折叠，点面板标题旁的列表图标可查看完整参数。
- 声明式界面按 [Interface.md](../../../sdk/docs/Interface.md) 组织。纵排、等宽横排和分组可以嵌套。画布由宿主在分配的矩形里绘制。滚出可视范围时，宿主不再调用该块画布的绘制回调。

## 接到宿主

窗口每帧调用 `const colors = inspector.theme.palette(c);` 取得当前窗口的文字和颜色。材质随 `c.theme.dark` 取色。用 `theme.surface(d, .field, 6, null)` 创建有凹槽的输入框，在返回的 `content` 中绘制，聚焦时调用 `focus(false)`，校验出错时用 `focus(true)`。按钮把 `ui.Interaction` 传给 `theme.surface`，共用同一套悬停、按压和键盘反馈。最后只需对这块表面调用一次 `end()`。

每个观察者保留自己的 `Panel.init(allocator)`，销毁时调用 `deinit()`。父布局分配宽高后，每帧把已校验的 Schema、规范化逻辑、当前修订、选区和撤销可用状态交给 `Panel.show(c, options)`。同级面板的 `options.id` 需稳定且互不重复。`options.layout` 和 `options.actions` 分别取自清单的 `ui` 和 `actions`。返回事件借用本帧的数据，跨帧保留前要复制。

- `select` 只更新观察者的列表路径和对象键。`options.slot` 可嵌入与自动参数表共享选区的宿主内容。`options.canvas` 负责声明里的独立编辑器，收到完整标识和分配的逻辑宽高。插件只使用公共 SDK 的绘制和交互回调。
- `preview` 替换当前临时预览。松手后 `commit` 带有按下时的修订和整组补丁。宿主清掉预览，按该修订提交一次。Esc、失焦、目标消失或换选导致手势取消。宿主移除整个面板时应主动调用 `cancel()` 并清除预览。
- `action` 含名称、参数和按下时的修订。布局内的动作直接使用声明参数，缺省时取参数 Schema 的根默认值或空对象。通用检查器为带参数的动作先显示临时表单，选中「执行」才发出动作。字段校验和实际执行由核心负责。
- 主程序拒绝提交时，可以在收到事件的同一帧调用 `restoreInput()`。返回 `true` 表示文本或动作参数及其原修订已保留。出现并发冲突时，按 Esc 回看当前值，再决定是否重新输入。
- `undo`、`redo` 由宿主处理。可见控件和少量预取行才会挂载。自定义布局的测量仍会遍历声明的节点。

## 列表读取和稳定键

桌面把当前只读快照的 `rowIndex` 借给 `options.index`。索引按每个实际数组单独保存 `$id` 到位置的映射，同一键可在不同父行下复用。不同观察者可以共享数据和索引，各自保留滚动位置和选区。选中最后一行时，参数绑定按键取值，行标题只在可见范围内读取。按下控件时保留目标路径和当时的值，手势不会持有过期的索引。

直接传入没有快照的 JSON、短数组或更换了数组的预览草稿，会走逐项校验。展开本地引用菜单时捕获当时的候选项，新增、删除、重排时仍要处理整组对象。此处的帧耗时不包含这些操作，也不包含 GPU 绘制和落盘。

在上面注册的任务内可以复测。基准按 100、1 万、10 万行分别比较原生列表、单独绑定、自动面板、选中末行和自定义布局。每组先画 8 帧，再统计 61 帧的 CPU 耗时。`capture_ms` 单列从已解析数据创建只读快照和索引的成本，同一行数只创建一次。

```sh
python3 -B tools/dev_task.py run panels-check -- zig build --build-file tests/system/ui/build.zig -j2 -Doptimize=ReleaseSafe test-rows
python3 -B tools/dev_task.py run panels-check -- zig build --build-file tests/system/ui/build.zig -j2 -Doptimize=ReleaseFast rows
python3 -B tools/dev_task.py run panels-check -- .local/tasks/panels-check/build/bin/rows
```

独立窗口调用核心的 Schema 校验、补丁和三方合并。历史只在内存里。动作测试检查发出的命令与参数，自绘测试使用局部绘制回调。实际插件动作、环境保存和第三方编辑器由[桌面集成测试](../desktop/README.md)验证。这些测试不涉及实体鼠标、音频播放或字幕输出。
