# 从后台动作导出文件

如果只要交给别人的成品，在 `job.start` 顶层指定 `output`。它是运行端本机上一个**尚不存在的新目录**的绝对路径，父目录须已存在。插件负责文件名和内容，目录由调用者选定。宿主按任务开始时的只读版本计算，成功后一次发布整个目录。导出不会给作品发号、导入素材、改逻辑或增加修订。其他人的编辑可以继续，核对来源用 `baseRevision`。

同一动作也能生成可采纳的新素材。此时省略 `output`，步骤见[后台动作](Jobs.md)。这两种调用都要传 `args`。文件路径不属于合成逻辑、动作参数、投影或观察视图。

```python
import time
job = c.call("job.start", space=space, id=target, name="write", args={},
             output="/Users/artist/Documents/片头交接")
key = dict(space=space, job=job["job"])
while job["status"] in ("queued", "running"):
    time.sleep(0.1)
    job = c.call("job.status", **key)
if job["status"] == "exported":
    print(job["baseRevision"], job["output"], job["files"])
else:
    print(job["status"], job.get("error"))
```

成功时 `files` 按文件首次写入顺序给出文件名和最终字节数，例如 `[{"name":"data.bin","bytes":4},{"name":"note.txt","bytes":3}]`。此时没有待采纳提案，`stagedCount` 为 0，`stale` 为 false，不能预览或提交。用 `job.discard` 删除记录，已经交付的目录保留。撤销编辑不删除外部文件。

## 写一个双用途动作

在同一源目录准备以下 `plugin.json` 与 `plugin.zig`。清单里的 `output:true` 表示该后台动作支持文件导出。动作检查这一次调用的 `c.exporting()` 决定走哪条路径。C 作者检查 `c->outputWrite != NULL`。

```json
{
  "abi":49,"name":"demo.blocks","title":"分块写入",
  "formats":{"demo.bytes":{"present":"value"}},"projection":"demo.bytes",
  "schema":{"type":"object","fields":{"file":{"type":"asset"}}},
  "actions":{"write":{"title":"写出","background":true,"output":true,
                      "args":{"type":"object","fields":{}}}}
}
```

```zig
const ct = @import("cutrans");

export fn ct_render(_: *ct.CT, values: ct.Value) ct.Value {
    return values;
}

export fn ct_action(raw: *ct.CT, _: ct.String, values: ct.Value, _: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    if (c.exporting()) {
        if (!c.outputWrite("data.bin", 0, "?") or
            !c.outputWrite("note.txt", 0, "abc")) return null;
        for (0..3) |i| {
            const block = c.buffer(1) orelse return null;
            block.bytes[0] = @intCast('a' + i);
            if (!c.outputWrite("data.bin", i + 1, block.bytes)) return null;
            if (!c.outputReset()) return null;
        }
        if (!c.outputWrite("data.bin", 0, "3")) return null;
        return values;
    }
    const data = c.buffer(4) orelse return null;
    @memcpy(data.bytes, "3abc");
    const id = c.store("data.bin", data.value);
    if (id == 0) return null;
    const next = c.clone(values) orelse return null;
    if (!c.putNumber(next, "file", @floatFromInt(id))) return null;
    return next;
}
```

用 `python3 -B mock.py 源目录 --action write --output` 试跑。模拟器只写临时目录，给出文件长度、SHA-256 和分块回收次数，结束后清理。去掉 `--output` 再跑一次，检查 `stored` 和 `result.file`。真实目录的发布、并发和取消须在运行端复验。

## 每次可写和可用的范围

- `c.outputWrite(name, offset, bytes)` 在返回前写完本块，随后可以复用这份内存。C 接口为 `c->outputWrite(c,name,offset,data,length)`。各文件独立按字节计数。偏移从零开始，可追加、交错写多个文件，或回到文件头修补长度。偏移不可大于当前文件长度，写入终点最多为 2⁶³−1 字节。零长度也可创建空文件。相同名称指向同一个文件，回填不截去后面的内容。
- 文件名为 1 到 255 个 UTF-8 字节，不含斜杠、反斜杠、冒号、ASCII 控制字符或 DEL，不能是单独的 `.` 或 `..`。不创建子目录。需同时满足当地文件系统的命名约束，注意大小写或 Unicode 规范化造成的重名。
- 每帧或每块取样结束后，调用 `c.outputReset()`，C 作者用 `c->outputReset(c)`。这会归还该块的取样、临时值、缓冲、资源及实例借用，清空 `state`。只保留入口直接收到的 `values`、`args`、`request`、动作名和调用分配器。下一块重新取子项。跨块保存的索引、文件名或编码器数据请自己复制到 `c.allocator()` 分配的内存，使用完毕及时释放。
- 两个回调仅在导出动作的调用线程有效。返回 0 或 false 表示失败或取消，立即退出。耗时计算中仍应检查 `cancelled` 或 `progress`。动作至少写一个文件，成功时直接返回原 `values` 句柄。不能使用 `store` 或返回修改过的逻辑。宿主会记住回调错误，即便插件忽略错误也不会发布半份结果。
- 宿主把文件写入目标同级的临时目录。运行中取消、失败或关闭空间时，工作线程退出本次调用后负责清理。发布时如果目标已被另一条任务占用，也会失败并保留原目标。已完成发布后取消不会删除文件。进程被强行终止或磁盘断开可能留下临时目录。
