# 当前声音基准

Winter 的两个声部现在分别由 `~winterGround`（和弦）和 `~winterMotives`（单音琶音）构建。`~winterField` 继续接收实时演奏与离线导出的调用。在 SuperCollider 中打开 [winter_demo.scd](../sound/winter_demo.scd)，执行括号内整段即可试听。演示中可用 `~winterRegion.(0)` 到 `~winterRegion.(5)` 选择脑区，下一小节开始交接。

A 的每个音有六个正弦分音，漂移深度从基音的 ±3 音分递增到第六分音的 ±8 音分。用 `driftAmount` 缩放漂移，用 `breathLevel` 调气流量，两者设为 0 可分别关闭。每次起音锁定 `strikeStrength`（0–1，默认 1），让弱奏时的气流比和弦更轻。和弦经过轻饱和与暗色低通，再进入空间效果。B 的滤波器随干声强弱开合，左右交替的回声和混响保留各自尾音。正式演奏沿用 A 的和弦时钟和 B 的逐音时钟；B 的 `voicingCrossfade` 决定新音从上一音高滑入的时间。

2026-12-06：作者选择音源试听③，B 改用真实弓拉颤音琴。正式双人与诊断默认配置中的 `roles.B.timbre` 均为 `bowed_vibraphone`。A 沿用正弦加法音源；B 的音序、速度、起音收尾、延迟和混响沿用各自配置，alpha 控制采样的明暗，眨眼邻音也使用同一采样。实时演奏和离线导出共用这个实现。

试听③的三段 VCSL CC0 延音录音已制成循环，随项目放在 `sound/samples/bowed_vibraphone/`；来源、处理方法、实测根音和文件指纹见其中的 `manifest.json`，许可见 `LICENSE.txt`。启动时先加载采样，按实测根音移调到 B 的音符。新录制保存采样指纹；旧录制按自己保存的 `winter` / `woodwind` 设置选择原合成音源。

以下为原加法音源的历史基准。

2026-11-17：作者选择 `reports/sdd_v1/f1_acceptance/winter/after.wav` 的声音方向，撤销后续锯齿失谐候选及其对比文件。原 WAV 保留，不覆盖。

恢复 `winter/source_before.scd` 中的原合成结构：每音正弦加法、B 固定持音 1.6 秒后释放、A 按原 bank 变化进入新和弦、旧槽锁定原音高。撤销后来 B 持续到换音及 A 显式首音触发的改动。原版本 A 启动触发早于初始音组写入，开头可能先锁定默认 65.41 Hz；这也是它与后来的加法对照在开头听感不同的原因。

按无刻度截图近似设置四项基础控制：

| 控制 | A | B |
| --- | --- | --- |
| Cutoff 基础值 | 1800 Hz | 2400 Hz |
| Resonance | Q 1.1 | Q 1.1 |
| Vol attack | 2.5 秒 | 0.8 秒 |
| Vol release | 6 秒 | 5 秒 |

Decay、sustain、音序、1.4 秒逐音间隔及原延迟/混响不变。旧滤波包络及明亮端点仍可提高实际 cutoff，因此基础 cutoff 不是整段恒定频率。截图的旋钮百分比无法换算成 GarageBand 精确物理数值；以上是听感方向的工程近似。

为收敛高频材料，原 12 个分音减为 6 个，幅度仍按 h^-1.65：1、0.3186、0.1632、0.1015、0.0703、0.0520。7–12 次分音删除。高次分音频率高并不等于振幅大；原第12次分音约比基音低35.6 dB，旧 WAV 测量无削波。这里减少高频材料是音色取舍。

代码入口使用 `performance_winter.scd`；四项数值集中在 `config/performance.json`。新试听为 `reports/sdd_v1/f1_acceptance/winter_adjusted/after.wav`，沿用原来的音量输出设置，没有再做 -24 LUFS 放大。保留单一调整版，不再生成锯齿候选和成套对照衍生。
