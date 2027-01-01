# 同一目录按平台取出 CTI

当多个目标都使用相同的[纯计算库](Portable.md)时，把它们放在一个分发目录中。目录只存一份公共库。提取时指定平台和需要的包名，工具从实际清单读取依赖，按依赖在前的顺序列出可直接安装的 CTI。

以下命令从公开 SDK 目录运行，使用 Python 3.9 以上、Zig 0.17.1 和内置 LLVM 22.1.8。

```sh
out="$(mktemp -d)"
python3 -B pack.py example/demo.scale "$out/scale.cti" --target portable64
for target in aarch64-macos aarch64-linux-gnu x86_64-linux-gnu x86_64-windows-msvc
do
  python3 -B pack.py example/demo.dial "$out/$target.cti" --target "$target" --lib example/demo.scale
done
python3 -B bundle.py create "$out/store" "$out"/*.cti
python3 -B bundle.py extract "$out/store" "$out/linux" --target x86_64-linux-gnu demo.dial
python3 -B bundle.py extract "$out/store" "$out/mac" --target aarch64-macos demo.dial
cmp "$out/linux/demo.scale.cti" "$out/mac/demo.scale.cti"
```

建立目录时应看到两个包名、五个内容对象。每次提取只读两个对象，先得到 `demo.scale.cti`，再得到指定平台的 `demo.dial.cti`。两份库完全相同，最后的 `cmp` 成功时没有输出。可以在同一条 `extract` 命令中按空格分隔列出多个根包，重复依赖只取一次。输出目录必须为新目录，失败时不会留下半套安装包。

- `index.json` 的 `format` 为 `cutrans.bundle/1`，`abi` 为 49。`packages` 按包名和目标查找整份 CTI 文件的 SHA-256。对象位于 `objects/<摘要>.cti`。CTI 内部的清单和位码摘要保持不变。空位码声明包使用 `declaration`，通用计算库使用 `portable64`，其余用上面的四种平台名。工具从内容核对目标，输入文件可任意命名。
- 同名包在一个目标上只允许一个版本。公共包与同名平台包并存、不同内容占用同一目标、依赖缺失、循环或 `link` 指向不能链接的包都会报错。建立目录时按平台分别核对清单。提取时只访问请求的根包及其 `requires` 和 `link` 所指向的对象，逐个复核文件摘要、包内摘要、包名和实际目标，再核对这一组清单。宿主安装和执行时仍会验证位码。
- 此工具处理可以独立安装的单文件 CTI。带 `--files` 的文件夹包须保留附件和收据，使用[插件仓库](Repository.md)交付。`uses` 的服务由接收环境选择，`installWith` 由仓库提供。提取只生成供安装的文件，不启动应用、不改用户的已安装包。支持交叉打包和提取的平台范围见[平台说明](Platforms.md)。
