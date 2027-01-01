# 八综织机公开约定

Cutrans ABI 49。按顺序安装完整的 `loom.lifts/` 文件夹（内有 CTI、附件、收据），再装 `loom.draft.cti`、`loom.swatch.cti`、`loom.cloth.cti`。每一层只声明紧邻的下层包。最外层和最内层调用使用联合编译，中间的 `loom.swatch` 动态调用 `loom.draft`。

可独立替换名为 `loom.lifts` 的包。使用 `const ct = @import("cutrans");` 和下列 C 调用约定。

```zig
export fn loom_lift(raw: *ct.CT, pick: u32) i32
```

`raw` 是调用者用 `linked("loom.lifts")` 取得的本次上下文。输入 `pick` 是从 0 到 7 的纬线号。返回 0 到 7 的提综号，越界、取消或出错时返回 -1。提供者独立管理附件和自己的实例，不传递实例指针。原版按输入 0 到 7 依次返回 0、2、4、6、1、3、5、7。

新建 `loom.cloth` 合成。唯一作品字段 `pick` 是 0 到 7 的整数，默认 2。空取样请求返回 JSON 对象，含纬线号 `pick`、提综号 `lift`、位掩码 `mask`。每纬提一综，掩码等于 `1 << lift`。默认请求应得 `{"pick":2,"lift":4,"mask":16}`，不需要时间字段。编辑器 `loom.cloth/weave` 底排用 `pick/0` 到 `pick/7` 选择纬线，上方突出显示提起的综线。

非零充足预算下，一个进程首次取样创建四个共享实例，每包各一个。原版由底到顶依次为 `lift-order/1`、`punch/1`、`shaft-bits/1`、`single-shaft/1`。替换包可自行定义底层实例。核对复用时用 `observe(stats=True)` 避开投影缓存。
