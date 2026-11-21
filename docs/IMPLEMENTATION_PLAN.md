# SDD 实现清单与验收对应

更新：2026-11-18。需求来源：[需求基准](REQUIREMENTS.md)。本文是目标实施顺序，不表示已有功能。旧实现事实仍见 [架构](ARCHITECTURE.md) 与 [技术记录](TECHNICAL_NOTES.md)。

## 1. 工作规则

1. 每项开始前核对需求 ID、已确认决策与本项验收条件。
2. 复用已有采集、因果预处理、原始记录/重放、OSC 和声音资源；不建立第二套实验数据管线。
3. 让功能进入同一个最终演奏系统。手动控制或固定输入只作为同一引擎的诊断方式，不另造一套 demo 音乐。
4. 用已确认的产品行为约束工程参数。不要在代码里继续加入咬肌→colour/amplitude、自主 LFO、tension 等已移出范围的功能。
5. 每项完成后记录改动、必要验证与未验证边界；更新本清单状态。仅测试通过不能标为真人听感已通过。
6. 若后续作者修订，先同步需求与本清单，再改实现；不要让程序和两份说明各讲一套规则。

## 2. 文件与职责

下面的新文件名是拟议位置，尚未创建；若实现时合并职责，应保持边界清晰并更新本表。

| 职责 | 当前可复用位置 | 拟议改动 |
| --- | --- | --- |
| 双路输入与连接 | src/window_engine.py；src/sdd/mapping_audition.py 的 connect_live | 提取/复用连接逻辑；为 A/B 分别绑定流和处理器，避免复制 LSL 发现与时间逻辑 |
| EEG 特征 | src/eeg_preprocessing.py；src/eeg_control_session.py；src/eeg_control_features.py；src/sdd/audition_features.py | 复用六通道功率与因果滤波；每通道独立有效性、本人基线；alpha 建立双类校准及两态判定 |
| EOG/EMG | src/sdd/association_features.py | 保留独立原始列、滤波与候选事件；EMG 输出只成为 speed 输入；禁止 EEG 低通误用于 EMG |
| 音乐决策 | src/sdd/music_mapping.py；src/sdd/performance.py | 保留旧录音兼容；PerformanceEngine/ParticipantState 维护独立音组、逐音与 brightness 目标；已支持按已归一化能量抽组，真实基线与 speed 接入待完成 |
| 调度与事件仲裁 | src/sdd/session_runtime.py；src/sdd/blink_protocol.py | 新增或提取 performance_scheduler.py，维护 A 选弦、B 5 秒选组、B 逐音时钟和事件优先级 |
| 最终流程与阶段 | src/sdd/mapping_audition.py；src/sdd/association_check.py；src/sdd/performance.py | F1 已从现有入口 --performance 调用统一音乐引擎；校准、关联建立和演出阶段待 F2/F7 接入 |
| OSC 与接收 | src/sonification/protocol.py；sound/eeg_organism_v2_receiver.scd；sound/music_audition_control.scd | 明确参与者目标、会话、控制序号、事件 ID 与新鲜度；扩展双人路由，不把 A/B bank 当参与者 |
| 音频 | sound/eeg_harmonic_field_v2_core.scd；现有 preset/support | A 持续和弦与独立 B 逐音声部；A drift 整组逐格重触发及 release 尾音池，B tremble 邻音交叉淡化；分离音符起落、控制过渡与事件生命周期 |
| 参数 | config/live_eeg.toml；config/association_check.json；config/performance.json；现有声音配置 | F1 音组、频谱端点、固定速率与包络已集中；输入/分析与后续状态参数待相应阶段；保留旧数据解释 |
| 记录/重放 | src/sdd/session_recorder.py；src/sdd/replay_source.py | 记录双人身份、校准标记、质量、概率选择、随机种子、实际应用时刻和事件生命周期 |

## 3. 实现顺序

### F0 — 需求落盘

状态：文档完成；功能代码未改。

产物：需求基准、本文、README 导航。已纳入作者最新的 B 五秒选组、speed-only、A 整组逐格 drift、事件优先级和失效决定。

### F1 — 双声部音乐基础与统一控制对象

状态：已实现并通过软件、NRT 与实时入口验证；扬声器听感待作者验收。详见 [F1 验收说明](F1_ACCEPTANCE.md)。

实现证据：`src/sdd/performance.py` 的独立 ParticipantState / PerformanceEngine，`config/performance.json` 六组 A/B 小调五声音阶材料，现有 harmonic-field 核心的可选高音带宽限制与 B 短包络。现有入口 `--performance --mode manual` 进入同一音乐引擎；`--render-performance` 使用完全相同 score 和 SynthDef 离线导出。固定音乐控制仅用于 F1，不声称双路 EEG、校准或概率映射已经完成。

本轮验证：4 项新测试、32 项原映射/协议回归通过；修改前后同 score 渲染及 A/B 单声部渲染成功；48 kHz 双声道、无削波、尾部静音；实际高音 1175 Hz、同和弦明暗谱重心约 385→885→385 Hz；实时引擎启动、播放和正常退出通过。AL-03 的主观反差、MUS-02 的柔和度与共同混音辨识尚需试听。IN-01 的独立数据流仍由 F2 完成，SEL-02 的真实 EMG speed-only 由 F3 完成。

对应：IN-01、MUS-01/02/03、SEL-02、AL-03/04。

- 定义独立 ParticipantState：输入状态、特征、音组、音序位置、speed、brightness、事件状态与待用目标。
- A 使用持续和弦，普通换弦交叉淡化；特殊 drift 的逐格齐奏与尾音重叠另按 F5 实现。B 使用自己的逐音调度和柔和短起音。
- 选择共同主音的小调五声音阶音组，A/B 各自选用；具体音符和八度列成可审阅配置。首版可用 A minor pentatonic 作为素材，属于工程配器选择。
- 调整 B 所需的音区与协议范围，避免旧 500 Hz 上限截断；处理高音泛音的带宽和混叠，不能只放宽数值上限。
- 泛音比例变化与总振幅增益分开；现有能量归一化不能宣称主观响度完全恒定。
- 本轮不加入自主 LFO；静态叠层与空间效果按声音需要配置。

验收：能在同一最终引擎中分别听 A、B 和合奏；A 普通换弦无明显重启，B 单音顺序可辨；明暗端点可在同一音高/和弦下区分。尚未接真人时明确记录验证来源。

### F2 — 双人采集、校准与阶段

状态：独立双路采集与重放已验证；USB 断开不影响另一路，插回恢复失败暂缓。三轮手动校准及样本检查通过合成测试，待真人验收；EMG 校准和演出阶段仍待实现。详见 [F2 分项验收与命令](F2_ACCEPTANCE.md)。

2026-11-18：静音入口 `--performance --acquire-only --mode live/replay` 使用 `duet_acquisition.py`，复用 `window_engine` 发现/选择、`ControlSession` 因果处理及 `SessionRecorder` / `ReplaySource`。保存独立时钟映射、原始八列、参与者身份与质量；单人可独立检查。三轮手动睁闭眼校准记录阶段和有效样本范围，并用当次信号计算 energy 基线和 alpha 统计。F3–F6 仍待接入。

官方 GUI 的 source_id 可相同，可用 `--stream-name-a/b` 指定 A/B，并可与 source_id 联合筛选。诊断模式固定到已解析的 outlet；上游重建 outlet 后需重新运行采集命令。GUI 暂停/恢复已实测。拔掉 A 的 USB dongle 时 B 继续收样，A 插回后手动恢复失败。详见 F2 分项说明。

同日操作核对修正：官方 GUI 的 source_id 可相同，已支持 `--stream-name-a/b`（可与 source_id 联合筛选）。诊断模式固定到已解析的 outlet，不自动恢复到其他同 ID 发布端；上游重建 outlet 后需重新运行采集命令。暂停送样本与拔插 dongle/重建发布端分开验收，后者尚未实测。详见 F2 分项说明。

对应：IN-01/02/03、ST-01/02/03/04、CAL-01/02、RT-01/02。

- 每人独立八通道流、处理器、时钟映射和质量状态；持续收集必要原始数据。
- 文本界面显示当前人、睁/闭状态、轮次、有效数据情况。引导者按键推进三轮；不创建语音队列。
- 最低有效数据量、滤波稳定和可分性由程序检查。按键到来不代表实际 alpha 已增强。
- 用睁眼段建立每通道 energy 基线，睁/闭两类样本建立 alpha 状态参数；EMG 沿用已有放松/活动校准方法，提示也使用文本与明确流程。
- 校准/alpha association 阶段禁用眨眼音乐事件；进入 performance 时按阶段规则启用，并清除跨阶段遗留事件。
- 预演 alpha 的受控音乐应突出明暗关联；B 常规演奏在 performance 运行。
- 预演校准/关联只检查当前人的功能依赖，不因另一位尚未连接或校准而触发 performance 的共享 hold。

验收：按键只移动阶段、不直接改变亮态；A/B 数据、基线不串用；无语音；三轮有可追溯样本范围；两类数据不足或不可分时如实显示，不伪造成功。

### F3 — 能量概率、咬肌 speed 与三个音乐时钟

状态：有效能量抽选及咬肌 speed 的三个独立时钟已实现。复用 CH8 的个人放松/活动校准；新增手动、原始录音重算及实时 speed 检查。真人六路 EEG 基线与整场阶段接入仍待完成，speed 检查使用等概率 EEG 来隔离速度作用。

对应：SEL-01/02/03、SPD-01/02/03、B-01/02/03、RT-03。

- 已实现：只接收 A/B 各自 CH1–CH6 已归一化能量与布尔有效掩码；先掩码再做稳定 softmax，合法零值保留，空集合不抽样。使用独立的 A/B 随机流，记录公共种子、概率和实际选中通道。覆盖 SEL-01 的抽选段、SEL-03、SEL-02 的候选隔离；不含真人基线或咬肌 speed。
- A 使用咬肌驱动的 0.125–0.5 次/秒选弦时钟。
- B 使用咬肌驱动的 1.25–5 音/秒逐音时钟，同时维护固定五秒的选组时钟。
- B 概率依据每 0.3 秒刷新；不要在刷新时发新音、抽组或重置时钟。
- 进入 performance 时有有效输入即完成首次选组，再启动后续周期；尚无任何有效设置时明确等待初始化并保持静音，不读取不存在的上次音组。
- B 选到新组后，下一单音从新组起点开始；抽到原组则继续原音序。长音型也不阻止中途换组。
- rate 随实时输入平滑更新；保持 phase 连续，避免输入更新把下一次发音不断推迟。
- 移除新引擎中的 jaw→colour/响度依赖，不让 CH8 影响通道竞争权重。

验收：同一领先 EEG 通道下其他有效组仍可被选中；无效候选不会被选中；相同 EEG 下改变 jaw 只改变对应 speed；B 五秒选组周期不随 jaw 变化；数据刷新与音符发生可分别观察。

必要软件验证：可控时钟验证三种周期、途中换组和停顿恢复；固定种子验证候选路由与复现，不用随机样本数量冒充艺术听感。

**首项独立验收**：从仓库根目录运行同一个演奏入口；不启动 LSL，不读真人 raw。回放只用 F1 已有的抽选机会（A 0.03/4.04 秒、B 0.04/12.04 秒），不是 F3 的正式选择或数据刷新时钟。

```powershell
python -m src.sdd.mapping_audition --performance --mode replay --session config/performance_selection_fixture.json --render-performance
```

输出 `reports/sdd_v1/f3_selection/{before.wav,after.wav,input.json,manifest.json}`。种子 8 下，CH1 一直是最高的有效能量，A 抽到 CH1→CH2，B 抽到 CH1→CH5；更高但无效的 A CH3 / B CH4 权重为 0，恢复有效的 CH6 即使为 0 也重新进入候选。没有首次有效抽选的声部不发音；已选组后的整路失效策略仍归 F6。

前后使用相同 Winter 合成器、固定普通明亮度、增益、空间、包络和逐音时点；随抽选改变的只有音组。保持播放音量一致，在两版同一秒点对听：

| 听哪段 | 判断什么 |
| --- | --- |
| 6.2–7.8 秒（A） | 4.04 秒已换组，听持续低弦是否从 D3 起的和弦变为 C3 起的和弦，改后留意 E4；不是一次亮度或速度切换 |
| 13.2–15.4 秒（B） | 12.04 秒抽组，12.64 秒下一音才生效；比较 E5→G5 与 G4→D5，音符间隔仍为 1.4 秒 |

首项历史验证：6 项新增、96 项全量测试通过（UDP 回环在沙箱外通过）。原对照 WAV 已按作者要求删除，合成 fixture 与测试保留。当前咬肌 speed 复用 CH8 因果处理和个人校准，A/B 时钟与 B 五秒抽组、0.3 秒概率刷新已接入 PerformanceScheduler；102 项测试通过，真实 CH8 raw 重算和合成实时音频链路通过。B 音符槽位为 36，覆盖 5 音/秒及现有 release 的重叠。手动速度对照及实时/重放命令见操作指南末节。下一项是将 F2 的个人 EEG 基线和正式阶段接到同一调度器，再做双人佩戴验收；speed 检查当前固定 EEG 概率。

### F4 — Alpha 两态 brightness

状态：首项「个人双类校准 → 两态判定 → 固定频谱目标」已接通单人预演重放，软件、离线 WAV 和实时播放入口已验证；扬声器听感待验收。详见 [F4 分项验收](F4_ACCEPTANCE.md)。

2026-11-18：`--performance --alpha-association --mode replay` 复用带标注的 A 原始记录，首对睁/闭标签只作拟合，之后仅以 P3/P4 因果功率判定。使用同一 Winter pad；只在预演路径启用分音权重目标，不用提示控制声音、不触发眨眼、不创建 B 声部。留出的后段已用相同和弦、声部、包络和空间参数渲染连续版与两态版。F2 的三轮手动采集、A/B 实时关联衔接、进入演出时锁回普通态仍未接通。

对应：AL-01/02/03/04、ST-01/02/04、CAL-02、RT-01/02；阶段与现场要求仅验证本分项涉及的路径。

- 替换连续 alpha→brightness 逻辑：本人双类校准→正常/增强状态→固定频谱目标。
- 使用合理滞回和短证据时间降低抖动；保留未知质量状态。
- 降低现有两秒窗口与多层平滑带来的延迟；评估短窗或因果带通功率估计，不通过削弱质量检查假装实时。
- OSC/合成端接收的是频谱目标及状态变化，不能拿提示阶段直接控制声音。
- 保持持续声源，音色响应不重新触发声音的慢 attack。
- performance 的 brightness 维持普通端点。

验收：普通/增强态内部不微调；只有状态进入/退出产生明暗过渡；睁眼但 alpha 达标也可触发；假 cue 不能触发；同一和弦的高低频谱占比与听感有明确差异。

延迟报告区分采样、特征、状态确认、发送和音频结果。没有动作真值/音频回环时，不把 cue 时间或已发送日志当端到端延迟证明。

### F5 — A drift、B tremble 与优先级

状态：A drift 已接入现有演奏入口，从原始 EEG 和 CH7 重算 F3 选组与眨眼。B tremble 待实现。

对应：EVT-01、EVT-A1/A2/A3/A4/A5/A6、EVT-B1/B2、ST-01。

| 可独立验收功能 | 对应需求 | 验收方式与状态 |
| --- | --- | --- |
| A drift 与优先级 | EVT-01、EVT-A1–A6、ST-01/02、SEL-01/03 | 同源重算选组、五格往返和独立尾音。用合成双路测试核对 A 暂缓期间 B 逐音与选组连续。现场眨眼检测与扬声器听感待验收。 |
| B tremble | EVT-B1/B2 | 从 B 当前单音下行至本组最近的可用音，短交叉淡化后返回。核对下一音边界和音组连续性。待实现。 |

#### A drift 重放验收

从项目根目录运行。`--session` 指向含原始八列、安静基线与 CH7 校准标记的 A 录音。省略 `--render-performance` 可实时播放。

```powershell
python -m src.sdd.mapping_audition --performance --mode replay --parts A --session 'D:/sdd-sonification/reports/sdd_v1/live_sessions/blink_live_retry01' --start 20.44 --duration 7.5 --render-performance
```

输出默认在 `reports/dev/f5_f3_replay/`。`before.wav` 和 `after.wav` 用同一 raw 片段、种子 8、F3 音组、普通频谱、包络和空间参数。`after.wav` 启用 A drift。旧试听只重算 CH7，和弦由 F1 的固定诊断时间线提供。

先用约 **9.82–20.09 秒**的本人安静段估计各通道 5/95 分位，并限幅归一化。如重放开始时有效候选未就绪，等待首次有效抽选。此次 CH1–4 为平线，P3/P4 各有 4 个不重叠有效基线窗。首次两通道都高于各自的 95 分位，概率各为 0.5，抽到 P3 的 G2/D3/A3/C4。旧试听片段的固定和弦为 D3/A3/C4/G4。此录音只有 A，CH8 未标注个人校准，A 以 0.125 次/秒的下限驱动选弦时钟。

- **0.8–1.7 秒**听新和弦里的低 G2。对比旧固定和弦时，保持普通亮度、A 独奏和其他合成参数一致。
- **1.840–2.340 秒**听 A 齐奏下行并返回。2.090 秒到中段；随后在 2.34–3.5 秒听前格的释放尾音。用同目录的 `before.wav` 对听无手势的 A。
- **6.441–6.941 秒**听第二次往返。第二次候选来自录音的间隔段，尚无动作真值。

`input.json` 保存原始记录指纹、候选能量、有效性、随机抽选、每格 MIDI、调度时刻、release 起点和待用目标。F4 预演仍用独立的 `--alpha-association` 重放。

首版使用五个起音时刻，按配置将顶部一音、两音各降一个八度，返程沿原排列。每格用 40 ms 起音和原 pad 的 6 秒 release。若 A 在返回时换弦，返回格至少发声 80 ms，新和弦仍在返回时刻启动。每格音高在起音时写入独立节点，释放完成后节点自回收。按每 0.5 秒最多五格估算，6 秒的释放窗内约有 60 组，另计短持音与边界起音。候选检测沿用录音自己的 EOG 校准和质量规则，手势 0.5 秒的锁定单独计时。

116 项自动测试通过。前后 WAV 均为 48 kHz 双声道、无削波、尾部静音，首次 drift 前逐采样一致。固定旧和弦的对照只改变了音高指令。F4 预演用同一 raw 片段与 `main` 对照，控制指令和两版 WAV 逐采样一致。实时重放正常结束，SuperCollider 记录 10 个 drift 节点的起音及释放。连续 15 次手势的调度测试覆盖 60 组以上重叠和弦及 B 指令隔离。现场传感器链路、扬声器听感和端到端延迟待验收。

#### 实施步骤

- 复用 EOG 候选与事件去重；优先减少误触，记录被拒绝候选原因。
- A 保存触发时当前和弦的顶部至中段 voicing 列；前 0.25 秒逐格下行，后 0.25 秒按原序返回，每格整组音同时重新起音。
- 前格音符进入 pad 的 release，新格起音；使用可重叠的和弦声部/包络池，保留独立尾音。不能用单个声部移位或现有双 bank 的交叉淡化冒充该手势。
- 为每格记录实际触发时间、voicing 和释放状态；配置路线和格数，验证手势按时返回。正常 A 的持续流动与事件中的有意重触发分别处理。
- 使用独立事件时钟安排完整路线，不让 0.3 秒刷新或旧 4 Hz 控制帧限制逐格起音。
- A 的 0.5 秒手势期间拒绝再次触发，暂缓 A 的选弦和音乐参数执行；采集与待用状态继续更新，B 不受此事件锁影响。
- A 返回顶部后解除事件锁并应用最新目标，不重放事件期间全部中间状态；release 尾音继续自然衰减，不延长不应期，不被正常换弦硬切。
- 已释放的每格声音保留触发时音高；后续和弦/音组更新只作用于相应新声音，不能重新调谐正在衰减的旧尾音。
- 估算高密度重复事件与长 release 的最大重叠声部、混音余量和释放生命周期；正常事件尾音不能因仅两个存储槽而被提前覆盖。
- B 对当前发声单音执行当前组内下方邻音→返回；短交叉淡化，不扫过音阶外音高。
- B 事件需完成返回；首版短时长与下一音边界仲裁由工程调度承担，不让下一音意外截断动作。
- pre-performance 不激活 blink；阶段切换不携带旧候选。

验收：一次眨眼只对应一次完整动作；A 每格是同和弦的整组 voicing 齐奏，0.25 秒到中段、0.5 秒返回顶部；前格自然 release，返回后尾音仍存在。重复消息/不应期候选不叠加；A 事件期间 B 继续；A 先返回再换弦；B 邻音来自自己的组；不以响度下凹或单音滑动代替 A 手势。

### F6 — 局部无效、保持、静音与恢复

状态：待实现。

对应：HL-01/02/03/04、SEL-03、EVT-A5、ST-04。

- 分开记录输入质量、音乐保持与音频进程健康，避免 watchdog 把传感器失效全部变成同一种淡出。
- 共享 A/B 状态表只在 performance 生效，不能阻断独立的预演校准/关联建立。
- 部分 EEG 无效仅调整有效候选集合；已有事件完整返回。
- A 全无效进入共享音乐保持，B 若有效则按末次组与 speed 循环。
- B 全无效时平滑静音并停止新音，优先于 A 全无效时要求 B 循环的条件。
- 单独 EOG 无效暂停事件，单独 EMG 无效保持末次 speed。
- 恢复只采用新鲜有效数据；清理过期事件，不补齐丢失节拍。
- 正常停止命令始终有效；应用退出释放节点，不能因为音乐 hold 而无法退出。

验收：逐项核对需求状态表，包括双方同时全无效；B 静音条件明确，A 不因 B 缺失而错误静音；恢复不爆发补播或重复事件。

### F7 — 完整流程、扬声器听感与当前操作说明

状态：待实现、待双人现场验证。

对应：全部需求。

- 将校准→alpha 关联→performance 接入同一个最终入口；整理旧 CLI 的迁移/兼容，避免用户面对多套 demo。
- 完成 A/B 原始记录、特征、质量、选组与音乐事件的可解释重放。
- 更新 README、LISTENING_GUIDE、ARCHITECTURE 与 TECHNICAL_NOTES 为最终实现事实。
- 用扬声器共同混音检查 A/B 可辨识、事件清晰、brightness 反差与弱起音/持续流动。
- 单人、合成输入与双人真人证据分开记录；不能用软件测试代替真人眨眼准确性与听感。

## 4. 最小验收清单

| 行为 | 需要确认的结果 |
| --- | --- |
| 双路隔离 | A 的输入不能误改 B 的选组或速度；明确的 A 全无效共享 hold 除外 |
| 明暗 | 真实 alpha 状态决定固定两端，提示按键不能制造状态 |
| 独立速度 | jaw 只改各人的指定 speed，B 五秒组周期保持独立 |
| 途中换组 | B 在下一单音进入新组，不等旧轮完成 |
| A drift 与优先级 | 整组逐格起音，0.25 秒下行、0.25 秒返回；手势结束后应用新设置，尾音继续，B 不停 |
| B 邻音 | 当前组内下方音再返回，音高变化可辨 |
| 失效 | 状态表每一格正确，合法低能量不被误判为无效 |
| 恢复/退出 | 不追赶积压，不重复事件，正常释放声音节点 |
| 实际体验 | 扬声器合奏里能够辨认自己的声部与引发的变化 |

不新增独立演示工程或大量自动生成报告。实现发生实际改变时，只运行与改变有关且能发现真实错误的检查。

## 5. 当前进度

| 功能 | 状态 | 实现证据 |
| --- | --- | --- |
| F0 需求与方案 | 完成 | 本文与 REQUIREMENTS.md；已纳入本轮最新回复 |
| F1 双声部基础 | 实现/软件与音频验证通过，待试听 | performance.py、performance.json、现有核心；[验收与命令](F1_ACCEPTANCE.md) |
| F2 双人采集/校准/阶段 | 双路采集/重放通过；USB 插回恢复暂缓；三轮标注和样本检查通过合成测试，真人及阶段接入待做 | duet_acquisition.py、duet_calibration.py；[验收与命令](F2_ACCEPTANCE.md) |
| F3 概率与时钟 | 抽选、咬肌速率与三个时钟软件通过；真人完整演出及听感待验 | performance.py 中 PerformanceScheduler、RateClock；见操作指南 |
| F4 alpha 两态 | 单人预演重放、两态和频谱验证通过；待作者试听及 F2 实时校准/演出切换 | `alpha_brightness.py`、`alpha_association.py`；[验收与命令](F4_ACCEPTANCE.md) |
| F5 音高事件 | A drift 重放已通过软件、离线与本机实时验证，B tremble 待实现 | performance.py、performance_winter.scd、performance.json |
| F6 无效与恢复 | 待实现 | 无 |
| F7 集成与双人验收 | 待实现 | 无 |


2026-11-16 ????????????? A/B ???????? B ?????????????????????????? F1_ACCEPTANCE.md???????????





2026-11-17: The author selected winter/after.wav, withdrew the later source experiments, and requested four basic controls from the reference image. See [current timbre settings](WINTER_TIMBRE.md). This supersedes the later source-comparison and indefinite-hold revisions. The current source uses six additive partials; no saw/detune candidate remains.
