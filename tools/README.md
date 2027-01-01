# 开发工具

以下命令从仓库根执行。先区分三种操作。改一个插件只需要[作者工具](plugins/plugin.py)，更新模拟源才运行[发布工具](plugins/publish.py)，交付一版完整软件才使用 [release](release)。

| 目录 | 用途 | 主要入口 |
| --- | --- | --- |
| 根目录 | 管理任务、缓存和构建输入 | [dev_task.py](dev_task.py) · [dev_space.py](dev_space.py) · [setup.sh](setup.sh) · [freeze.py](freeze.py) |
| [build](build) | 构建 LLVM 运行组件，维护平台工具和 NanoUI 补丁 | [build_runtime.py](build/build_runtime.py) · [Linux 组件与两套目标依赖](build/portable) · [nanoui.patch](build/nanoui.patch) |
| [plugins](plugins) | 查源码和依赖、编译、发布、选择用户 | [catalog.py](plugins/catalog.py) · [plugin.py](plugins/plugin.py) · [factory.py](plugins/factory.py) · [publish.py](plugins/publish.py) · [studio_user.py](plugins/studio_user.py) |
| [release](release) | 按同一组输入交付签名宿主、公开 SDK、插件和镜像 | [build_release.py](release/build_release.py) · [release_plugins.py](release/release_plugins.py) · [build_image.py](release/build_image.py) |
| [maintenance](maintenance) | 只读清点旧发行物、仓库和使用者 | [dev_releases.py](maintenance/dev_releases.py)，从 `dev_task.py releases` 进入 |

## 从公开源码准备开发环境

主程序使用 Zig 0.17.1 和 Python 3.9 或更高版本。仓库保留 NanoUI 的补丁。第一次在新检出的源码里构建前，在仓库根获取对应的 NanoUI 源码，应用一次补丁。

~~~sh
git clone https://github.com/justrach/nanoui.git vendor/nanoui
git -C vendor/nanoui checkout --detach 0528aaa5a9fe2b2041b3ac8f6df0291acd1f5edc
git -C vendor/nanoui apply --check ../../tools/build/nanoui.patch
git -C vendor/nanoui apply ../../tools/build/nanoui.patch
python3 -B tests/tooling/source_layout.py
~~~

构建桌面程序和完整装配应用是两个步骤。LLVM 运行组件另见 [build](build)，语音原生依赖见 [speech.sh](plugins/speech.sh)。源码不含本机已安装的工具链、语音模型、素材或历史发行包。[独立 SDK](../sdk/README.md) 的 deps 目录按照 [dependencies.json](../sdk/dependencies.json) 从插件源码生成。

## 先做哪一步

先执行 `python3 -B tools/dev_task.py list` 和 `python3 -B tools/dev_task.py space`。只看文件或更正文档无需另建任务。要试编译、打包或启动临时用户时，给 `TASK` 选一个未用过的名称。下例编译桌面并检查版本入口。

```sh
TASK=desktop-check-01
python3 -B tools/dev_task.py start "$TASK"
python3 -B tools/dev_task.py build "$TASK" -j2 test
```

`test` 只运行桌面 `--version`，完整验证看[测试导航](../tests/README.md)。任务内重复执行 `run "$TASK" -- 命令` 即可复用缓存。用 `$CUTRANS_SCRATCH_DIR` 存临时产物，用 `$CUTRANS_PROOF_DIR` 保留精简报告。这两个变量由任务设置，须在受管命令内部展开。

## 改插件

- 查中文名、反向依赖和共享源码的影响范围，见[插件索引](../docs/插件索引.md)。调整清单或编译输入后用 `python3 -B tools/plugins/catalog.py --write` 刷新索引，用 `--check` 核对。
- `plugin.py build 包名` 只写指定包的作者产物。`plugin.py check 包名` 检查源码、SDK、目标和附件是否对应。要在宿主仓库外独立试编译，按[均衡器示例](../docs/开发目录.md#从当前任务进入)导出源码和依赖。
- `publish.py publish` 把选定产物发布到模拟源。源里缺少的依赖和推荐实现会从作者产物补齐，已发布的依赖要更新时需一起点名。安装用独立的[模拟用户](../dev/README.md)。
- 语音组件构建、示范音色和本机声库分别看 [speech.sh](plugins/speech.sh)、[speech_resources.py](plugins/speech_resources.py) 和 [banks.py](plugins/banks.py)。个人声库和本机权重不进入公共发行。

## 准备完整交付

先核对 [version.zig](../src/host/version.zig)、[公开协议](../sdk/docs/Contract.md)和[构建输入](freeze.py)。在同一任务内先运行第一条命令生成 `scratch/compiler.zip`，第二条命令在独立目录预检。两步均不写入正式交付目录。

```sh
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tools/build/build_runtime.py
python3 -B tools/dev_task.py run "$TASK" -- python3 -B tools/release/build_release.py --host
```

1. 新构建预检通过后，以同样的方式执行 `tools/release/build_release.py --freeze`，生成 `out/releases` 中的新目录。已有发行物用 `--check` 核对，或在托管任务中用 `--rebuild` 从空目录重建再比较。
2. 在托管任务运行 `tools/release/release_plugins.py`，用已冻结 SDK 独立编译，生成归档、插件仓库和离线包。需要同时刷新作者产物才加 `--keep-dist`。镜像由 `tools/release/build_image.py` 单独制作，内容为应用和说明。
3. 核对[发行布局](../tests/release_layout.py)，运行所需的[专项测试](../tests/README.md)，再用 `python3 -B tools/dev_task.py releases` 查看历史依赖。确认改动合入、记录保留、进程退出后，按[收尾步骤](../docs/开发任务与构建回收.md#一次开发怎么做)执行真实验收并回收。旧发行和私人作品另行处理。
