# F2 分项验收：独立双路采集

2026-11-18。独立双路采集已通过软件及本机 LSL 验证；三轮手动睁闭眼标注、样本检查及本人 EEG 基线已接入静音入口，待真人试跑。尚未接入 alpha 状态判定、EMG 校准和 EEG→音乐映射，不改变 F1 声音。

| 当前 stage 的独立验收项 | 需求条目 | 验收方式与状态 |
| --- | --- | --- |
| 双路采集与记录 | IN-01/02（输入部分）、IN-03、RT-02（采集/分析时间部分） | 软件回归、本机双路收样、落盘、分别暂停/恢复和同输入重放通过；USB 断开不影响另一路，插回恢复未通过（暂缓）；双人佩戴待验证 |
| 三轮手动校准与样本检查 | CAL-01/02 | 合成测试通过，真人待验证；按键只标注，样本不足或不可分则拒绝 |
| 本人 energy/alpha 基线及 EMG 校准 | IN-01、CAL-02 | 已记录睁眼 energy 基线和两类 alpha 统计；EMG 校准、alpha 判定及演出接入待实现 |
| 预演关联与演出阶段切换 | ST-01/02/03/04 | 待实现；只检查当前功能依赖、禁用预演 blink、清理跨阶段事件 |

## 本机操作

先检查连接，再安排真人佩戴。检查两块板能否同时各输出一条八通道原始 LSL 流，不需要先找两个人接电极；没有佩戴时读到的数据不能当作有效生理信号，也不能验收校准。真人检查时每人使用自己的八通道：CH1–CH6 EEG（CH5/6=P3/P4）、CH7 眼周 EOG、CH8 咬肌 EMG，并沿用已确认的参考/BIAS 接法。

每个 OpenBCI GUI 窗口连接一块板并发布一路 LSL。双开本机的 GUI v6.0.0-beta.1 时，应使用下面的启动脚本给两个窗口分配独立的 BrainFlow 解压目录。默认双开会争用同一份 `BoardController.dll`，第二个窗口会卡在启动画面。

在项目根目录 PowerShell 启动 A。若 A 已在正常采集，保留该窗口，关闭卡住的 B，直接执行下方 B 的启动命令。

```powershell
.\scripts\start_openbci_gui.ps1 -Instance A
```

在 A 窗口选择 `LIVE (from Cyton)`、`Serial (from Dongle)`、A 的 COM 口和 8 通道。点击 `Start Session`、`Start Data Stream`，再在 `Networking` 中选 `LSL`、`TimeSeriesRaw` 和类型 `EEG`，把名称设为 `participant_A`，开启 LSL 输出。保持 A 运行，再启动 B：

```powershell
.\scripts\start_openbci_gui.ps1 -Instance B
```

B 窗口选择 B 的 COM 口并重复配置，LSL 名称用 `participant_B`。F2 程序从这两路 LSL 读取。若使用两套原版 Cyton，同室板/dongle 配对应使用不同无线信道，见 [官方多板说明](https://docs.openbci.com/Cyton/CytonRadioChannel/)。

用下面的命令列出当前可见的流、名字和 ID：

```powershell
python -c "from src.window_engine import list_openbci_lsl,describe_lsl_stream; from dataclasses import asdict; import json; print(json.dumps([asdict(describe_lsl_stream(s)) for s in list_openbci_lsl()],ensure_ascii=False,indent=2))"
```

下面的采集命令接收并保存两路数据。`--stream-name-a` 和 `--stream-name-b` 必须与上一步列出的 A/B 流名称一致。

官方 GUI 的 `source_id` 固定为 `openbcigui`，两个发布端可能相同，所以优先使用不同的流名称绑定；原 `--source-id-a/b` 仍支持具有唯一 ID 的发布端，也可以和流名称一起用于筛选。详见 [官方发布端代码](https://github.com/OpenBCI/OpenBCI_GUI/blob/master/OpenBCI_GUI/NetworkStreamOut.pde)。

```powershell
python -m src.sdd.mapping_audition --performance --acquire-only --mode live --stream-name-a "participant_A" --stream-name-b "participant_B" --confirm-live-hardware --acquisition-output reports/sdd_v1/duet_inputs/take01
```

运行后只需观察终端，不用按睁闭眼阶段键，也不用主动眨眼/咬牙。这一步还没有校准或音乐映射。按 Q 或 Ctrl+C 退出；可加 `--duration 60` 自动在 60 秒后退出。目录必须尚不存在；省略 `--acquisition-output` 会自动创建唯一目录并打印位置。不需要音频设备或 SuperCollider，不启动语音提示。只连接一人时省略另一人的选择参数，另一人显示 `disconnected`，不阻止当前人采集。指定了源但找不到它时明确报错，不改绑到另一条流。

终端每秒显示 A/B 的样本数、样本年龄、有效性原因、六通道原始 4–40 Hz 能量和八通道独立质量。默认因果滤波稳定 30 秒、分析窗 2 秒、特征更新 4 Hz；稳定前显示等待。energy 是原始功率，不是已经完成三轮校准的归一化控制。EOG/EMG 在本项保留原始列及质量，未经过 EEG 低通，也未接入事件/速度。

先检查 A/B 的流确实来自不同板、两边 `samples` 都持续增长。测试断流时建议先不要拔 USB：只在连接 A 板的 GUI 点击 `Stop Data Stream`，保持 GUI 会话、Networking 发布端和 Python 开着；等 5 秒，检查 A 的 `samples` 停止增长、样本年龄增大，B 的 `samples` 继续增长。再点 A 的 `Start Data Stream`，应看到 A 样本数恢复增长，之后重等约 30 秒滤波稳定加 2 秒分析窗；最后交换 A/B 测试。这检验一路暂停/恢复不阻断另一路，不证明硬件信号没有串扰。

拔掉 USB dongle 是另一项硬件断开测试。插回后可能需要在对应 GUI 重新选 COM 口、连接、Start Data Stream，并确认 Networking 的 LSL 输出恢复；本程序不会替 GUI 操作。若 GUI 重建了 LSL 发布端，当前诊断模式要求 Q 退出 Python 后重新运行采集命令（使用新输出目录），重新确认身份和时钟。为避免共用 source_id 时自动接到另一位的流，已关闭 LSL outlet 的自动恢复。此前“恢复后重等稳定”仅指原发布端恢复送样本，不能当作拔插 dongle 自动恢复已验证。

重放命令读取上次保存的 raw，再交给同一个处理器计算。可以把设备都关闭，将 `--session` 路径换成本次实际录制的目录。默认输出目录 `reports/sdd_v1/duet_inputs/` 由 Git 忽略，下面列出的验收记录保存在采集电脑上。

```powershell
python -m src.sdd.mapping_audition --performance --acquire-only --mode replay --session reports/sdd_v1/duet_inputs/take01 --acquisition-output reports/sdd_v1/duet_inputs/take01_replay
```

`metadata.json` 保存源身份、初始 LSL correction/monotonic offset、处理配置、代码文件哈希；`records.jsonl` 保存带 A/B ID 的全部 raw、原 LSL 时间、映射后的样本时间，以及状态/错误记录。采样率异常与各通道质量分开记录；非有限 raw 值用 JSON null 原位保留，重放还原 NaN。重放使用同一处理器及记录的参与者/时间，输出状态记录，不再复制 raw。当前只支持本分项生成的采集记录；旧单人 raw 仍走原入口。时钟 correction 当前在连接时各取一次，长时间跨机漂移尚未测量；样本年龄不是端到端可听延迟。

## 本机验收记录与待做操作

- **GUI 暂停/恢复已实测（2026-11-18）：** `reports/sdd_v1/duet_inputs/live_pause_A_20261118_173524_300`。两路各八通道，持续时约 250 Hz；A 停样约 10.8 秒时 B 继续收样，B 停样约 21.1 秒时 A 继续收样。恢复后两路各自保持原 outlet UID，原 Python 进程重新收样，各自约 32 秒后恢复分析。全程无 `input_error`。最后两路由操作员停止，后台定时采集只再记录状态，未继续写原始样本。
- **单路已实测：** A 预先暂停、发现不到 `participant_A` 时，显式绑定 A/B 的命令拒绝启动，没有把 A 绑到 B；只绑定 B 的命令持续录制 15 秒，收到 3740 个样本，记录在 `reports/sdd_v1/duet_inputs/pause_A_B_only_20261118_172538_857`。
- **同输入重放通过：** `reports/sdd_v1/duet_inputs/live_pause_A_20261118_173524_300_replay_174436_198`。A/B 分别重放 58160/54950 个八列样本，复现两次独立暂停、恢复与滤波重置（全程分别为 3/4 次）。按样本时间对齐的 53 个 A 窗和 48 个 B 窗，能量、观察采样率和质量状态均一致（数值按浮点容差比较）。终端状态打印未逐秒对齐，不要求相同；重放在最后一批 raw 后结束，不复制原始数据，也不重放最后两路关闭后的空等时间。

### USB dongle 断开与恢复（恢复失败，本轮暂缓）

实测记录 `reports/sdd_v1/duet_inputs/usb_disconnect_A_20261118_175743_044`：A 拔掉后停止送样并记录一次 `LostError`；B 持续收样到 480 秒录制结束。A 插回后手动重连初始化失败，随后 A 的 GUI 启动也失败，原因未确认。此项不阻塞后续软件开发；演出不得依赖 USB 拔插自动恢复。以下步骤仅供将来复验。

**背景与目的：** GUI 暂停只停止送样；拔 USB 可能让 GUI 丢失串口、重建 LSL 发布端。检查 A 的物理断开是否影响 B，以及 A 恢复后软件是否仍绑定正确的数据源。

1. 先确认哪个 USB dongle/COM 口属于 A、哪个属于 B。在两边 GUI 启动 `Data Stream` 和各自的 `TimeSeriesRaw` LSL 输出。保持两个 GUI 打开，等后台双路采集确认两边都在收样。
2. 收到采集就绪确认后，只拔 A 的 USB dongle，不关 B、不拔共同的 USB hub。等约 10 秒，再把 A 插回原 USB 口；记下 GUI 是否报错、串口是否消失或变化。
3. 如果 A 没自动开始出数，在 A 的 GUI 重新选择正确 COM 口、启动会话及数据流；若 LSL 关了，重新开启 `participant_A`。保持 B 原样，告知后台采集方已完成及哪些步骤需要手动恢复。
4. 检查 B 的样本数是否持续增长，以及 A 恢复后 outlet UID 是否相同。原 outlet 恢复送样时检查原进程是否重新收样；若是新 UID，检查旧进程没有改绑，再用新目录重启双路采集，重新核对 A/B 身份、时钟映射和收样。新进程读到数据不算旧进程自动恢复。

### 双人佩戴输入检查（待安排，不是校准）

**背景与目的：** 无人佩戴的原始数据只能验收传输。此项确认各人的八个通道确实归属本人、通道身份和质量可核对，避免把坏通道带入后面的校准。

1. 两人分别用自己的 A/B 板，按前面已确认的八通道布局与参考/BIAS 接法佩戴，核对 GUI、COM 口与 `participant_A/B` 的归属。
2. 两边启动 `TimeSeriesRaw` LSL，等后台开始新的一轮静默采集；先保持自然安静，不需要做三轮睁闭眼、不需要做诱发动作或听声音。
3. 保持两路运行，等采集方核对样本增长、时间状态、八列和各通道质量。坏通道按人、按通道记录；有问题先修正再复测。这不是 alpha、EMG 或动作识别验收。

## 三轮手动睁闭眼校准（真人待验）

**目的：** `participant_A` 是演出角色和流名，不是个人档案；每场新 A 用自己的当场数据，不继承上一位的校准。B 是固定表演者，但重新佩戴或信号条件变化仍应重校；当前实现每次运行重新采集，不加载历史基线。六通道 EEG energy 与 P3/P4 alpha 用三轮睁闭眼；眨眼用 EOG 安静噪声估阈值，咬肌用 EMG 放松和活动估量程。后两项不属于本命令，不在这一步练习，也不把一次固定阈值当作对所有来宾通用。

1. 目标参与者佩戴完成并开启自己的 `TimeSeriesRaw` LSL。用 Windows 可按键的终端启动下列命令；另一位可以不在线。测 B 时将 `A`、`--stream-name-a participant_A` 分别换成 `B`、`--stream-name-b participant_B`。
2. 等文字显示输入 `ready`（默认约 32 秒），由引导者把焦点留在终端，告知参与者睁眼并按第一次空格。之后按屏幕提示完成「睁眼→闭眼」三轮：每个阶段建议先预留约 20 秒，且等屏幕报告有足够有效窗再按空格。最后一段闭眼结束后再按一次空格提交；`Q` 或 `Ctrl+C` 会保留已录数据，但标记为未完成。
3. 看 `CAL … accepted/rejected/incomplete`，并查看 `records.jsonl` 最后一条 `calibration_summary`。`accepted` 只表示这次 P3/P4 的睁闭眼 alpha 数据量和分离度达到门槛；每个 EEG 通道的睁眼 energy 基线另列，无效通道不伪造结果。该结果尚不驱动声音。失败先看具体原因，再用新目录复测，不用这次结果强制进入增强态。

```powershell
python -m src.sdd.mapping_audition --performance --acquire-only --mode live --calibrate-participant A --stream-name-a participant_A --confirm-live-hardware
```

按键时间、每段范围及获选窗口都保存在 `calibration_marker` / `calibration_segment`。跳过每段开头 1 秒；窗口必须完全落在该段内、通过时间和相关通道质量检查，每类每轮至少有两个不重叠的有效 alpha 窗。接受要求闭眼 25 分位高于睁眼 75 分位、闭眼中位数至少为睁眼的 1.2 倍，且三轮方向一致。这是软件验收初值，不是保证每个真人都可分。现有 raw 重放只重算输入特征，不重算人工标注或校准汇总。

三轮校准接入后，F2 专项 12 项、完整回归 76 项通过。合成测试验证单人 B 不依赖 A、入选窗口可追溯、坏通道不会产生基线，以及不足、不可分或中止不会生成有效 alpha 结果。真人是否达到门槛和实际需要多久尚未验证。

## 验证边界

“自动化验证命令”就是让 Python 自己用预先写好的假输入检查程序，最后告诉你通过或失败；不用接板、戴电极、操作 GUI 或按测试动作。它不能代替真人硬件验证。只想重跑本功能的检查，运行 `python -m unittest tests.test_duet_acquisition`；下面长命令还会检查相关旧功能有无被改坏：

```powershell
python -m unittest tests.test_duet_acquisition tests.test_live_eeg tests.test_performance tests.test_sdd_session tests.test_mapping_audition tests.test_association_check tests.test_audio_protocol
```

固定合成输入覆盖：发现顺序不影响身份、重复/歧义绑定拒绝、冲突单位拒绝、连接失败关闭已开 inlet、两路独立时钟、9 倍功率对照、局部坏通道、断流重置不影响另一人、采样率异常、单人不依赖另一人、缺失样本可记录、现有 CLI 采集→同输入重放结果一致、正常退出关闭 inlet。

首轮上述测试组合共 71 项通过。2026-11-18 操作说明修订时补上同 source_id 按名称区分、关闭歧义自动恢复，以及一路 inlet 报错时另一路继续且错误日志不刷屏的检查；更新后组合共 73 项通过，本分项共 9 项。2026-11-18 在本机双路验证后重跑上述完整组合，仍为 73 项通过。终端 `OK` 表示代码检查通过，`FAILED` 表示存在失败。

本机双路 LSL 已验证；独立的 inlet 时钟映射不等于硬件采样同步。双人佩戴、硬件时间同步、长时间漂移、身体动作准确性与双人现场均未验证。声音代码、score 和参数未变，本轮无需前后音频试听。F1 软件/音频工作已结束，先前扬声器听感边界仍然保留。
