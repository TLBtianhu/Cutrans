# 按动作选择实现

两个作者可以只共享一份格式包。格式包约定函数的语义、请求和返回值，宿主负责查找实现、校验参数、借用代码并把本次任务交给选中的包。使用者和实现者各自直接依赖格式包。安装某个实现不会改变已有动作或作品。实际的[语音合成约定](Speech.md)在独立 SDK 的 `deps/ct.speech` 中有可打包的清单。

## 三份声明

约定包的 `formats` 可以声明一个调用入口。它没有合成时可以只有清单。名称和符号由约定包的作者决定。

```json
{"abi":49,"name":"demo.api","title":"统计约定","formats":{"demo.stat":{"entry":"measure"}}}
```

一个提供者实现约定，公开本实现需要的参数对象。也可以声明空的 fields。可在 args 对象上写 title 给整组参数命名。参数由动作临时持有，引用的资源和附件须可解析。提供者的附加依赖只写在自己包里。

```json
{"abi":49,"name":"demo.mean","title":"平均值","requires":["demo.api"],
 "implements":{"demo.stat":{"args":{"type":"object","fields":{
   "weight":{"type":"number","default":1,"title":"权重"}
 }}}}}
```

调用者在 `requires` 中列出 `demo.api`。下例是其 `actions` 中的一项。公共输入仍由调用者提供。不要在根字段重复声明 `provider` 和 `options`。

```json
{"analyze":{"title":"统计","capability":"demo.stat",
 "args":{"type":"object","fields":{"count":{"type":"integer","default":5}}}}}
```

## 先查再提交

在目标合成上查询 `candidates`，传入 `action="analyze", path="/provider"`。空字符串表示尚未选择，不能执行。按包名选择，同名标题不构成身份。用 `action="analyze", args={"provider":"demo.mean"}, path=""` 读取返回的 `schema`。它就是当前表单的根 Schema，含普通字段、提供者枚举和对应的 `options`。对嵌套字段也用相同的 args 查询候选。切换实现时去掉旧 options，选定新实现后重新获取参数。不可用或已卸载的选择会报错，不自动改选。

一次提交的动作参数可以写成 `{"count":5,"provider":"demo.mean","options":{"weight":2}}`。桌面表单、MCP 和任务启动都使用同一份展开规则。提供者的声明只定义自己的参数。请求由调用者根据公开约定构造。提供者无法假定调用方的私有逻辑布局。

## 调用

```zig
const ct = @import("cutrans");
const Measure = ct.Function("demo.stat", "measure",
    fn (*ct.CT, ct.Value, ct.Value) callconv(.c) ct.Value);
```

消费者在 ct_action 中对 `Measure.selected(c)` 判空，然后用 `api.invoke(.{request, c.get(args, "options")})` 调用。提供者用相同原型导出 `measure`。C 调用者用 symbol 查找 `@demo.stat` 和 `measure`，必须用返回的绑定上下文。入口只在声明该能力并选中实现的动作内有效，不能借此调用同包其他私有函数。值的寿命与普通调用相同。选中实现的代码只在本次调用期间借用。提供者若要跨任务复用实例，由提供者自己借用并注册析构。调用者不得把动态选中实现的函数地址存为自身实例的长期回调。参见[类型化绑定](Calls.md)。

后台工作固定本次实现和其依赖。运行实例、附件和后续静态依赖按提供者身份解释。切换选择不改变在途任务。临时选择不会写进作品的包列表。采纳结果后若需要记录来源，由调用者记录本次提供者和提供者返回的实际生成信息。确需继续引用的素材或资源仍须在逻辑 Schema 中声明。
