# 在 Cutrans 0.46 复测独立入口

目录按服务用途划分。这里的 21 个包均按 ABI 46 打包。各子目录中的构建 87 和 88 实测记录供对照。

## 先选一个入口

三个示例用 [Workspace.h](../../sdk/api/Workspace.h) 生成 GUI 根控件树。窗口把当前 `route`、事件和尺寸交给服务，服务自行决定如何排布工具。操作已有合成仍通过正常的编辑事务。切换页面或更换呈现包不会往作品中增加一个服务依赖。

- [校样桌](schema/README.md) 的 GUI 声明 `uses: ["schema","canvas"]`。工具栏按窗口宽度改变标题，表单按面板内容宽度切换单双栏。先用它试不同作者的 GUI、表单和画布如何组合。
- [棱镜](prism/README.md) 在同一个包里提供 GUI、Schema 和 Canvas。可以用它检查自定义取景后，GUI 命中、截图和 MCP 取得的画面是否一致。
- [双人校样台](inspect/README.md) 还提供 MCP 和独立通信入口。可以用它检查多个连接共同挂接视图，以及错误布局在真正挂载时的诊断。

仅想替换一个服务时，可参考[取景](surface/README.md)、[属性面板](return/README.md)、[命令入口](adapter/README.md)或[编码器](packets/README.md)。需要自己开窗口可参考 [AppKit](shell/README.md)。[终端入口](glance/README.md)示范局部读取，[音画合成](hybrid/README.md)演示不同观察者如何使用同一投影。

## 复验方法

从仓库根目录执行。在下表选一个脚本和参数，替换示例命令最后的路径和参数。每次使用已登记的独立任务名，使不同测试的截图和报告互不覆盖。

```sh
D="$PWD/out/releases/Cutrans 0.46 · 构建 109"
E="$PWD/examples/services"
python3 -B tools/dev_task.py run 任务名 -- python3 -B "$E/prism/verify.py" "$D"
```

| 脚本相对路径 | 参数 | 主要核对内容 |
| --- | --- | --- |
| `prism/verify.py` | `"$D"` | 逐像素复核、撤销、重开 |
| `schema/accept.py` | `"$D/SDK" 109` | 自适应表单、改值期间重排、卸载 |
| `inspect/check.py` | `"$D/SDK"` | 共享视图、画面留白、错误字段定位 |
| `surface/verify.py` | `"$D/SDK"` | 舞台和内嵌画布的可见区域与手势 |
| `return/verify.py` | `"$D/SDK"` | 更换表单、多选、动态布局 |
| `adapter/verify.py` | `"$D/SDK"` | 多个 MCP 提供者与同一桌面共编 |
| `packets/verify.py` | `"$D"` | 编码器替换、同帧复看、无编码器的桌面 |
| `hybrid/verify.py` | `"$D/SDK"` | 音画按需读取与局部编辑 |
| `shell/exercise.py` | `"$D"` | 独立 AppKit 窗口、试算和提交 |
| `glance/verify.py` | `"$D"` | 终端局部读取与版本冲突 |

仅验证打包和安装时可运行 [examples.py](../../tests/system/authors/examples.py)。它会在新的用户目录中安装本组 21 个包和其他早期样例及所需依赖，再重新打开。涉及外部调音内核的样例只校验 Cutrans 插件清单。
