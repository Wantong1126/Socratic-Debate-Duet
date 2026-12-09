# Winter 彩排调试与试听

本轮在 main 的未提交工作上继续，昨晚的 06–10 均已完成。10 使用另一套和弦族，属于候选试听。现在接入正式入口的版本保留原六组和弦，修 A 眨眼音区、B 边界选择与长音退出，并启用可配置的四拍换弦。完整试听为 13，听感取舍仍由实际试听决定。

## 实际路径

双人 live 与 `--remap-performance` 默认读取 `first_live.json`。加载器先读其中引用的 `winter_sound.json`，再用入口文件的同名顶层键覆盖。覆盖是整块替换，例如 `alpha_association` 整块覆盖。常规试听默认读 `performance.json`。两个入口的和弦、句型和这轮修复共用同一文件，现场入口另有连续亮度、一秒 alpha 窗口和个人校准参数。普通录制回放读 metadata 保存的完整配置。`D:\sdd-first-live` 为这轮提供旧原始录制，当前命令从 `D:\sdd-sonification` 导入代码。

| 文件 | 在本次彩排里做什么 |
|---|---|
| `mapping_audition.py` | 解析 live、普通回放、重新映射命令，选配置与运行入口 |
| `duet_performance.py` | 两个人的校准、原始数据推进、演奏状态、录制和回放 |
| `association_features.py` | 从眼电找眨眼，从咬肌算用力程度及个人校准 |
| `alpha_brightness.py` | 算后脑 alpha 强度和明暗控制值 |
| `performance.py` | A 选弦、B 选型、咬肌速度、眨眼动作、四拍交接及发送指令 |
| `winter_motives.py` | B 的拍子、休止、音区、下一颗音和滑音起止音 |
| `performance_winter.scd` | A 的泛音与包络，B 的颤音琴采样、滑音、音槽、回声混响和输出 |

这些文件都参与本次原始数据重映射。JSON 填数和开关，Python 根据当前数据决定弹什么和何时弹，SCD 接到指令后真正发声。独立 `winter_arp.scd` 是 demo 的另一只时钟，正式彩排的音符由 Python 排。

## A 为什么挤

中央 C 记 C4。实际六组是 F3 的 F2 A2 C3 E3 G3，F4 的 F♯2 A2 C♯3 E3 G♯3 B3，C3 的 C3 E♭3 G3 D4，C4 的 G2 C3 D3 G3，P3 的 C3 E3 G3 B3 F♯4，P4 的 A2 D3 G3 E4 F♯4，和设计表一致。

05 每段来自乐谱第 83–93 秒。段内 0 秒延续 P4 和弦，1.753 秒换 F3，6.815 秒回 P4。7.315 秒 A 眨眼，旧五步是

```
A2 D3 G3 E4 F♯4
G2 A2 D3 E3 F♯3
F♯2 G2 A2 D3 E3
G2 A2 D3 E3 F♯3
A2 D3 G3 E4 F♯4
```

E4、F♯4 被折低一个八度，第二步还把 G、A 挤在低处。F♯2、G2 的频率只差约 5.5 Hz，一起持续时容易出现粗糙的起伏。新的五步保留 D3 G3 E4 F♯4，上面四音每次仍齐奏，低音单独按 A2→G2→F♯2→G2→A2 走。相同音名在低处密集持续、叠上六个漂移的泛音，与钢琴衰减音的听感可以相差很大。

A 代码每步同时触发整个和弦，没有逐颗上行的琶音。05 的 A 单独段里，快速变化来自五次整组重新起音、不同八度的重排和空间余音。B 独奏里另有清楚的上滑。09 用相同音和八度比较钢琴与静止 A；11 用原 patch 单独听空间、漂移和重触发。

11 第一段为原湿声，第二段只关 A 混响，第三段在第二段上只关泛音漂移，第四段相对第二段只拿掉眨眼的五次触发。A 回声原本为零。06 只改变眨眼排列。饱和、泛音与原静止配音的审美取舍可从 09 继续判断。

原和弦族的 F♯m11 与 Cm(add9)、Csus2/G 没有共同音，交叉淡化时值得重点听。旧十秒的 P4↔F3 已有三个共同音，仍出现低位挤压。08 第三段和昨晚整场 10 提供另一套自然音和弦族作候选，具体音列见旧调试任务书。本次正式配置先用原表。

## B 同时有点音和滑音的来源

05 的 B 单独段以段内起点计算，0.862 秒 P3 点 A5；1.690 秒 P4 从 E3 滑向 F♯5，按住约 3.99 秒，释放 6.8 秒；1.925 秒 P3 又点 F5，2.440 秒点 A5，2.987 秒点 C6。7.956 秒还有 C3 的 A4，9.628 秒有 F4 的 E6。这十秒原来确实有 P3 十二音、P4 一音、C3 一音、F4 一音。P4 有独立长音槽，后来的点音不会抢走它。回声和高八度混响还会延长与重复这些音。

demo 固定 90 拍、B 固定 Fmaj9 的音集合，每八小节才换目标。原 MP3 底部由 A 锁在约 65.41 Hz 的四路漂移声音产生；今日 demo 已正确触发实际 Fmaj9。现场 A 真正选六组和弦，B 只有旋律音槽及自己的空间效果，没有另一台常驻和弦乐器。P4 的长滑可以形成持续背景。

原彩排按个人归一化的 4–40 Hz 频段能量加权抽签。输入经过两秒分析窗与平滑，随后按个人校准裁到 0–1。spectral centroid 表示频谱重心偏向多少 Hz，本入口没有用它给六通道排名。原 86 次 B 选择中 45 次选中最高或并列最高，复核一致；39 次输入有并列最高。

旧流程的时间分四段。输入改变先经过分析窗与刷新；每五秒抽签决定目标；等下一个四拍边界开始 16 秒混合；旧 P4 再按自己的持音、6.8 秒释放和房间余音退去。75 秒目标已回 P3，84.64 秒仍可能新发 P4，说明延迟同时发生在选择和混合。新流程在每个四拍边界直接读最新有效能量最高者，并列保留当前者，否则按固定通道顺序破平。新型独占普通新音，已有旧干声 0.15 秒淡出。按谱休止可能让第一颗新音稍晚，回声和混响仍有尾音。

07 复用昨晚的五秒最高选择对照，原 15 音混四型，候选 25 音全 P3。本轮正式版改为边界当下读值，十秒内 22 音全 P3。全场 138 个 B 决策全部选最高或并列最高，六型都实际发声。音数增多是否太密、P3 是否更好认需要听 07 和 13。日志的第一颗新音时刻可在 audit 的 B_changes 查，输入在两个分析窗之间何时首次变强无法从每五秒一次的旧选择日志精确反推。

## 合奏与同步

05 原工程增益下，40–150 Hz 内 A 与合奏平均能量都约 −34.2 dBFS，B 约 −70.3 dBFS，十秒深低音以 A 为主。B 的滑音、A 的新和弦与双方旧余音在更高处重叠。B 起音正确并不保证滑到终点时和弦仍相同。原段内 1.690 秒开始滑向升 F，0.063 秒后 A 已换含 F 自然音的 Fmaj9。

昨晚 08 最后两段已完成候选和弦族的同步比较。本轮 12 使用原六组和弦、同一套新 B 和 FX，只改 A 即时或等四拍。即时段在段内 1.753、6.815 秒换弦，同步段在 3.987、7.143 秒换弦，各多等 2.234、0.328 秒。第一处 A7sus4(add13) 的 A2 D3 G3 E4 F♯4 与 Fmaj9 的 F2 A2 C3 E3 G3 交接；第二处相反。交接保留 1.3 秒 A 交叉淡化。新 B 此时都是 P3，换弦时旧干声短退，新音从新和弦取，双方房间余音仍可叠加。

本轮先启用同步作为可试听的现场默认，A 实际变化的中位等待约 1.41 秒，最长约 3.22 秒。这个等待换来了明确的共同和声边界，是否值得需比较 12。JSON 的 `chord_update` 改为 `immediate` 即可回到即时。原六和弦是否仍刺耳、湿声多少合适，不能由音符一致率判定。

## 试听顺序

文件都在 `recordings/winter_rehearsal_20261208`，短对照各段响度约 −22 LUFS，即人耳感到的平均音量接近。

| 顺序与文件 | 听哪里 |
|---|---|
| [05 原问题](../recordings/winter_rehearsal_20261208/05_same_ten_seconds.mp3) | A 0–10 秒；B 11–21 秒；合奏 22–32 秒 |
| [09 键盘与 A](../recordings/winter_rehearsal_20261208/09_six_chords_keys_ground.mp3) | 六组从 0/9/18/27/36/45 秒开始，每组先四秒键盘，4.5 秒后四秒 A |
| [11 A 单因素](../recordings/winter_rehearsal_20261208/11_A_single_factors.mp3) | 0–10 原湿声，11–21 干声，22–32 干声无漂移，33–43 干声无眨眼；比较每段后 3 秒 |
| [06 A 音区修复](../recordings/winter_rehearsal_20261208/06_A_blink_voicing.mp3) | 7.3–7.9 与 18.3–18.9 秒，听五步低处挤压是否减轻 |
| [07 B 规则对照](../recordings/winter_rehearsal_20261208/07_B_one_pattern.mp3) | 1.7–6 与 12.7–17 秒，听一句是否清楚，以及点音密度 |
| [12 原和弦同步](../recordings/winter_rehearsal_20261208/12_original_chords_sync.mp3) | 0–10 即时，11–21 同步，留意两次和弦交接 |
| [13 正式入口整场](../recordings/winter_rehearsal_20261208/13_integrated_original_chords.mp3) | 0–20 秒开场，20–28 秒异色和弦交接，56–71 秒长音，83–93 秒本次诊断片段 |

## 实现、证据与复现

配置新增 `a_blink_voicing=bass_only`、`chord_update=b_bar`、`motive_arp.phrase_selection=highest_at_bar`。`performance.py` 执行手势、最高选择、先和弦后旋律的提交；`winter_motives.py` 执行边界判断和单一出音权；SCD 的 phraseEpoch 让旧音槽干声用 0.15 秒退出。没有这些字段的旧快照保留旧折叠、即时换弦与混合规则。两套旧策略测试固定旧配置，另加新策略的边界、并列、有效性、六和弦手势与退出回归。

实际重映射走正式命令并生成整场 WAV、发声 score、原始输入、配置快照和声音哈希。修补 `duet_performance.py` 的重映射归档，使其也带格式标记和输入事件，能够重新验证。live 入口用一秒合成数据、静音方式检查配置加载与录制，真实设备现场发声仍需现场复核。

在仓库根目录运行，输出使用尚不存在的目录。

```powershell
Set-Location -LiteralPath 'D:\sdd-sonification'
.\.venv\Scripts\python.exe -X utf8 -m src.sdd.mapping_audition --performance --duet --mode replay --remap-performance --session 'D:\sdd-first-live\recordings\duet_20261203_210438'
```

上面按当前现场配置重算，播放从正式合奏开始。导出文件时追加 `--render-performance --performance-output 'reports/dev/winter_my_render'`。下面读取本轮最终归档，按保存配置静默验证所有记录。

```powershell
.\.venv\Scripts\python.exe -X utf8 -m src.sdd.mapping_audition --performance --duet --mode replay --session 'reports/dev/winter_integrated_final_v3_20261209' --no-audio --performance-output 'reports/dev/winter_my_replay'
```

日志可证实选择、音高和先后，渲染可证实声音实际生成、峰值和尾音，悬浮感、协和程度与句型辨认需人耳评价。既有未提交工作和原始录音均保留，新增音频编号从 11 开始。

## 资料对应的设计取舍

- POSER 先单独演示音色，再要求在组合中辨认。本轮沿用独奏再合奏的听辨顺序，B 六型能否辨认单独验收。[原文](https://interactive-sonification.org/files/HinterbergerBaier2004-PPO.pdf)
- Sensorium 可把生成音约束在调式集合。本轮 B 的目标音跟随实际 A 和弦，生理数据决定弹法与速度。[声音映射](https://onlinelibrary.wiley.com/doi/full/10.1155/2011/724204)
- Sethares 将音色的频谱与协和感联系起来。本轮先用同音同八度键盘对照，再逐项移除漂移和空间效果，检验音色和配音的共同作用。[作者论文说明](https://sethares.engr.wisc.edu/papers/consance.html)
