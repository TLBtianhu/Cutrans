# MCP 指针回执独立验收

在托管任务中执行，最后一个参数是含 SDK、应用包和 Plugins 的冻结发行目录。

```sh
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/authors/pointer_receipt/probe.py 'out/releases/Cutrans 0.49 · 构建 116'
```

脚本从空用户开始，只安装 MCP 服务和现场打包的游标尺。编辑图直接交付 RGBA，不需要 PNG 服务。游标尺只把百分数交给下游，完整逻辑还含一条不随指针改动的备注。

第一笔从 25% 拖到 80% 后取消。第二笔拖到 65% 后，在 90% 处松手，再撤销。检查默认回执、当次显式请求的完整草稿、同一连接中两位观察者拿到的投影、编辑图每个像素和修订号。成功后精简记录写入 `$CUTRANS_PROOF_DIR/receipt93.json`。

构建 93 的实测中，普通投影省略 `preview` 参数时，回包也省略该字段。显式传 `preview=True` 时，读到草稿返回真，读到已提交投影返回假。取消除 `cancelled:true` 外还带合成号和修订号。手势说明里的示例默认请求 PNG，需要额外安装编码服务。本例用 `delivery={"encoding":"rgba"}` 检查原始像素。
