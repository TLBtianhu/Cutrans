# 模拟服务器与用户

`dev/sources/main` 是日常模拟源，`dev/users/main` 是日常模拟用户。两者独立保存。发布新包不会改动已安装的副本，下载也不会改写作者的编译结果。按包名查[源码](../docs/插件索引.md)、[编译记录和收据](../docs/开发目录.md#插件路径索引)。

直接双击 0.46 的 macOS 应用，默认使用 `~/Library/Application Support/Cutrans-46`。要启动模拟用户，按下面的方式显式指定 `--home`。保留原有的 `sources/local` 和 `users/studio` 供查阅 0.39 记录，后者含私人数据。请勿向这两个目录发布或安装。

构建 109 和 108 的 117 个公开包逐个核对后，清单、位码和附件完全一致。日常源和用户已安装的 117 份副本继续沿用，无需重装。切换到 ABI 46 前的构建 107 存放在 `dev/history/abi45-build107` 下，其中 `sources/main` 是当时的日常源，`users/main/Packages` 是已安装的副本。此前的构建 106 和 0.44 分别保留在 `dev/history/abi45-build106` 和 `dev/history/abi44`。这些记录不参加检索、依赖解析或编译。

## 试用日常模拟源

从仓库根执行。先检查当前源，确认有要试的包。第二条命令在本机提供下载服务，结束后按 Ctrl+C 停止。

```sh
python3 -B tools/plugins/publish.py check --repo dev/sources/main
python3 -B tools/plugins/publish.py serve --repo dev/sources/main --port 8780
```

在另一终端启动日常用户。仅在新建一个空用户时执行一次 `python3 -B tools/plugins/studio_user.py --home dev/users/main init`。已有用户直接运行下面的命令。

```sh
d="$PWD/out/releases/Cutrans 0.46 · 构建 109"
python3 -B tools/plugins/studio_user.py --home dev/users/main run --source http://127.0.0.1:8780 -- \
  "$d/Cutrans 0.46.app/Contents/MacOS/cutrans"
```

先看终端打印的 `CUTRANS_HOME` 和来源。当用户已经选过来源时，优先使用 `Settings/sources.json`。其次查 `--source` 和 `CUTRANS_SOURCE`。三项都没有指定时，日常用户 `dev/users/main` 取 `dev/sources/main`，其他用户取应用旁的插件仓库（如有）。要切换保存过的地址，到首页「插件」中修改。要单独试发行快照，把上面两条仓库命令的 `--repo` 改为 `"out/releases/Cutrans 0.46 · 构建 109/插件仓库"`。不要向快照发布新包。

验证首次下载请用[托管任务](../docs/开发任务与构建回收.md)内的 `$CUTRANS_SCRATCH_DIR/user` 新建空用户。使用 `init --packages` 会预装离线包，无法判断下载是否成功。需要检查真实请求、安装收据和断网重开的结果时，直接运行[分发测试](../tests/README.md#安装与断网重开)。

## 检查个人视图在何处

环境保存在用户的 `Environments` 下。只改取景时，检查同一用户下的 `Views/<名字>.view` 和 `Settings/resume.json`。未绑定文件的临时视图随进程结束。首页「继续编辑」按环境和本机配置选择恢复列表，再按文档 `uid` 找到改名后的文件。要保留两个独立副本，用「存为副本」生成新标识。

用 `view.entries` 找现场名，再用 `view.read` 指定 `entry` 检查内存。等 `view.flush` 完成后，用 `view.saved` 指定 `name` 读取文件，在 `document.entries` 里核对同一现场。详见[视图文件](../sdk/docs/ViewFiles.md)。

只分享作品时用 `env.export`，需要交接的视图另存。要完整复制同一版本的模拟用户，先确认保存完成并退出程序，再用 `python3 -B tools/plugins/studio_user.py --home 新用户目录 clone 原用户目录`。这会复制个人视图、设置和私人包。新目录须独立，长期用户按用途命名，不随构建号重复建立。
