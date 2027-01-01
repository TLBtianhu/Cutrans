# 小词表普通话

`solo.mandarin` 只依赖公开的 `ct.speech`。作者先按冻结 SDK 的 `docs/Speech.md` 和 `docs/Capabilities.md` 独立编译并记录源码、CTI 摘要，再通过发行的签名应用和二进制包联调。没有使用模型、外部合成器、录音、音频模板或网络服务。

[voice.zig](solo.mandarin/voice.zig) 的词表将 39 个字映射成声母、韵母和声调。它处理相邻三声、「不」和部分叠词的变调，用声调控制脉冲频率，混入气流噪声，再随发音过程改变四组共振峰。输出为 24 kHz 单声道 16 位 PCM。常速和快读分别用 `pace=normal` 和 `pace=quick`，后者把音节与停顿缩短到约 78%。语言提示不改变读音。词表外的字会令整批失败。

从仓库根目录复验，替换为已登记的任务名和配套发行目录。

```sh
python3 -B tools/dev_task.py run "$task" -- python3 -B tests/authors/free_speech/verify.py "$release"
```

[verify.py](verify.py) 在临时目录用 SDK 打包，并将同一算法另编成原生库做逐样本对照。它给空用户安装必要服务、分段配音及本插件，在 MCP 批量生成五句，在签名桌面的离屏窗口选择「快读」、执行和采纳。卸载插件后，两个入口都重新打开作品。脚本核对配音包原始字节与收据、生成记录、保存依赖、WAV 和音频投影。临时文件随测试回收，报告、截图和试听文件保存在 `$CUTRANS_PROOF_DIR`。

先听 `line1.wav` 到 `line5.wav`，再对照「妈妈爱我」「我爱妈妈」「爸爸爱我」「你好」「小猫来了吗」。另有 `quick.wav`「你好，妈妈爱我」。合成音色偏机械，「好」的气声较弱。样本比对验证接入和顺序，听辨仍需人工判断。
