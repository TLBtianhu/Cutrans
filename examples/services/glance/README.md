# Glance · 单字段工作台

这是给 Apple Silicon Mac 的独立终端入口。只安装 `glance.panel` 即可操作已打开的空间。它使用 `frontend` 和 Foundation，既不加载出厂窗口，也不需要 MCP。另附的 `glance.book` 是验收用的灯位簿。两者之间没有包依赖。

## 使用

下面是独立作者在自己工作区安装的方式。仓库内复测请直接用后文的托管命令。将 `SDK` 指向构建 109 的公开 SDK，`CUTRANS` 指向同版应用内的 `Contents/MacOS/cutrans-headless`，`PANEL_CTI` 指向要交付的包的绝对路径。所有终端使用相同的 `CUTRANS_HOME`。已有桌面或 `serve` 时沿用该运行时，空机时另开终端执行 `"$CUTRANS" serve` 并保留标准输入。

```sh
python3 -B "$SDK/pack.py" panel "$PANEL_CTI"
python3 -B -c 'import json,sys; print(json.dumps({"op":"install","args":{"path":sys.argv[1]}}))' "$PANEL_CTI" | "$CUTRANS" run --attach
printf '%s\n' '{"op":"env.list","args":{}}' | "$CUTRANS" run --attach
```

从回复的 `spaces` 找到空间号。假设是 s1，可在两个终端各执行一次。

```sh
"$CUTRANS" frontend glance.panel s1 author desk
```

假设第 1 号合成是验收用灯位簿，以下命令分别查看标题和顶层字段、读取第一盏灯的亮度、将游标移到 12.5 秒、改亮度为 40，再查看提交结果。

```text
open 1
get /lights/0/level
seek 12.5
put 40
sync
quit
```

输入值用 JSON，文字要带双引号。例如先 `get /lights/@key/name`，再 `put "主灯"`。一次成功提交会清空本地旧读数，再写入需先 `sync` 或 `get`。遇到冲突，客户端保留最后一次失败输入。用 `sync` 看其他窗口的结果，确认仍想改这个字段再用 `retry`。切换到另一合成或字段后不能误用旧输入。退出即丢弃本地未提交内容。

共享视图由空间、观察者和视图名共同定位。重新运行相同命令会读回合成号、时间和上次查看的稳定路径。另开独立视角可将 `desk` 改成另一名字。关闭所有终端仍能回到原视图，前提是运行时仍持有该空间。重启运行时只恢复已保存作品。

## 构建 88 复测

在仓库根目录用已注册的开发任务执行。回收后复测请另建任务，并相应替换命令中的任务名。

```sh
python3 -B tools/dev_task.py run glance88 -- python3 -B examples/services/glance/verify.py 'out/releases/Cutrans 0.46 · 构建 109'
```

`verify.py` 只用公开的 `SDK/pack.py`、`SDK/client.py`、应用内的 `cutrans-headless` 和同一构建的 `Plugins/ct.mcp.cti`。两份包在全新临时目录中打包。测试以独立 `CUTRANS_HOME` 启动空白 `serve`，先装自己的两个包，核对唯一服务是 frontend。先通过伪终端走中文交互，另用标准输入输出驱动相同插件。随后才装出厂 MCP，借助 `Client(mode="attach")` 连接同一空间。全程未装 GUI。脚本退出时清除临时用户和包，精简报告写入 `$CUTRANS_PROOF_DIR/glance.json`。

本次实测通过 36 项检查。两份同名合成各有两盏灯，其中一份附带 524,288 字节无关备注，另一份备注为空。在同一运行时里分别用新客户端 `open` 对应编号，再 `get /lights/0/level`。下表只算插件至运行时连接上的 UTF-8 JSON，每个方向都计入行尾换行。追加启动参数 `--trace` 可复核每条命令。

| 操作 | 发送 B | 接收 B |
| --- | ---: | ---: |
| 合成信息 read(metadataOnly) | 63 | 62 |
| 该插件公开声明 discover | 63 | 383 |
| 指定修订和路径的 read | 81 | 92 |
| 上述三次合计，两份作品一致 | 207 | 537 |
| 另计两次 view.update，空备注 / 大备注 | 242 | 350 / 351 |
| 提交前 view.attach | 79 | 196 |
| 亮度从 25 改为 40 的 patch | 125 | 22 |

第一次对比把视图操作和内容读取加在一起，发现大备注组多收到 1 字节。分开记录后，差异来自第二次 `view.update` 的视图序号 `generation`，两组分别为 7 和 10。合成读取没有随备注变长。此处未计入安装、创建测试作品、MCP 独立连接和终端本地显示，也不能据此推算运行时内部的内存及磁盘成本。不同插件的公开声明和选中的字符串字段本身也可能很大。

另一个容易混淆的地方是视图序号与作品修订。MCP 移动游标后，原客户端用旧序号移动游标会得到 `StaleView`。但它仍能用先前读到的 `revision` 和 `/lights/@key/level` 修改主灯，哪怕 MCP 已把主灯换到第二行。另一终端同时改同一亮度会遇到冲突，待核对后显式重交。切换到另一行或字段后不能将这笔输入重交到新对象。提交前挂接用于复核当前目标，和提交分属两次请求。即使这两次之间其他窗口切换了目标，补丁仍固定指向读取时的合成及稳定路径。

最终两个终端及 MCP 均断开，再接回同一具名视图，恢复到 18 秒、主灯亮度 52。另一观察者停在 34 秒。保存完成后重启运行时，亮度仍为 52，视图已清空。没有运行中的空间时入口直接失败。本次覆盖终端交互，未验证原生图形窗口、画布、播放或实时推送。看到其他入口的最新操作需要 `sync`。
