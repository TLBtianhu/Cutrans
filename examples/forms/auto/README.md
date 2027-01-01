# 镜头帧数预算

`blind.auto` 用 C11 实现，界面由宿主根据 `plugin.json` 的五个字段自动生成。给镜头填上编号、成片时长和整数帧率，就能估算需要渲染的帧数。剪辑需要转场余量时，打开“首尾预留”，填写每端多留几帧。

唯一投影 `blind.frameBudget` 返回镜头号 `shot`、成片帧数 `cutFrames` 和交付帧数 `totalFrames`。秒数乘以帧率后四舍五入，最少 1 帧。默认的 5 秒 × 24 fps 得到 120 帧，加上首尾各 12 帧共 144 帧。改成 6.5 秒得到 156 帧和 180 帧，关闭预留后两者都是 156 帧。

## 用公开 SDK 复验

在本目录的托管任务内运行，`SDK` 指向公开 SDK 的绝对路径。初测时版本查询会生成空的 `a.o`。随构建 71 交付的工具已将查询移到临时目录。

```sh
python3 -B "$SDK/mock.py" .
python3 -B "$SDK/mock.py" . --values '{"duration":6.5}'
python3 -B "$SDK/mock.py" . --values '{"duration":6.5,"includeHandles":false}'
python3 -B - "$SDK" <<'PY'
import os, subprocess, sys, tempfile
from pathlib import Path
scratch = Path(os.environ["CUTRANS_SCRATCH_DIR"])
with tempfile.TemporaryDirectory(dir=scratch) as work:
    subprocess.run([sys.executable, "-B", Path(sys.argv[1]) / "pack.py",
                    Path.cwd(), scratch / "blind.auto.cti"], cwd=work, check=True)
PY
```

安装后可在空白空间用 SDK 的 `Client` 会话 `c` 对照 GUI 验收。

```python
s = c.call("blank")["space"]
i = c.call("create", space=s, plugin="blind.auto")["id"]
rev = c.call("read", space=s, id=i)["revision"]
c.call("patch", space=s, id=i, revision=rev,
       patches=[dict(op="replace", path="/duration", value=6.5)])
assert c.call("observe", space=s, id=i)["value"] == dict(
    shot="A01", cutFrames=156, totalFrames=180)
```
