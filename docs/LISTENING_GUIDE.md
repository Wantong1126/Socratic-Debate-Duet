# 操作指南

## 正式双人演奏

| 人员和声部 | 串口 | OpenBCI GUI | LSL 流名 |
| --- | --- | --- | --- |
| A，你，低和弦 | COM3 | v6.0.0-beta.1 | `participant_A` |
| B，受邀者，弓拉颤音琴单音 | COM4 | v5.0.8 | `participant_B` |

### 先让两人同时试听

先接好两副耳机，再启动 VoiceMeeter Standard。A1 选华为 USB 有线耳机，A2 选 Redmi 立体声耳机。A1、A2 是两副耳机的出口，和演奏者 A、B 的编号无关。虚拟输入的 A 按钮要亮，虚拟输入和输出 A 的 Mute 都要关。确认没有选到扬声器。更换或重插耳机后，重新核对设备，必要时在开演前用 Menu → Restart Audio Engine。

下面的试录不需要脑电板，会把电脑内置麦克风和音乐分轨保存在本机 `recordings/duet/` 的新目录中。先用低音量。

```powershell
Set-Location -LiteralPath 'D:\sdd-sonification'
& .\.venv\Scripts\python.exe -X utf8 -m src.sdd.mapping_audition --recording-test
```

| 试录时间 | 两人应该听到的声音 |
| --- | --- |
| 0–6 秒 | 音乐静音。说几句话供录音检查，耳机不回放话筒。 |
| 6–14 秒 | A 的低和弦 |
| 14–22 秒 | B 的弓拉颤音琴单音 |
| 22–30 秒 | 两声部合奏，约 24 秒变亮，27 秒回到原来的明暗 |

启动时会显示 A1、A2 选择的设备和混音器音量。看到「未找到」时，先核对 Windows 播放设备和接线。录音有音乐但虚拟输入表不动时，检查 Windows 音量合成器中 `Voicemeeter Input` 和 `scsynth` 的音量、静音及输出设备。虚拟输入有信号而共用输出 A 没信号时，检查 A 按钮、静音和推子。两处表都在动，耳机仍然听不清时，核对两副耳机各自的音量和连接。**Windows 输出音量和 VoiceMeeter 输入推子都会影响听感，每次只小幅调整一处。** 两处表都在动也要分别戴上耳机试听。程序只读这些设置，不会自动调大音量或切换设备。

### 连接脑电板

在两个 GUI 中分别启动 Data Stream 和原始时序 LSL（v6 选 Networking → LSL → TimeSeriesRaw，v5.0.8 选 TimeSeries 并关闭滤波）。LSL 把板子的原始信号送到演出程序。每路为八通道 µV，CH5/CH6 是 P3/P4，CH7 采眨眼，CH8 采咬肌。双人现场用表里的流名查找，找不到同名流时也接受 `participantA`、`participantB`。普通 Windows PowerShell 即可，两个 GUI 都从这个窗口启动，三个程序都不用管理员权限。先关掉已打开的重复 GUI。下面的执行策略只对两个启动进程生效。

```powershell
Set-Location -LiteralPath 'D:\sdd-sonification'
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\start_openbci_gui.ps1 -Instance A
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\start_openbci_gui.ps1 -Instance B
```

按表配置并启动两路原始流。确认两路八通道、单位和接线后，在同一个普通窗口运行以下命令。

```powershell
Set-Location -LiteralPath 'D:\sdd-sonification'
$py = 'D:\sdd-sonification\.venv\Scripts\python.exe'
$env:PYTHONUTF8 = '1'
$env:SDD_SCLANG = 'C:\Program Files\SuperCollider-3.14.1\sclang.exe'
$take = Join-Path $PWD "recordings/duet_$(Get-Date -Format yyyyMMdd_HHmmss)"
& $py -m src.sdd.mapping_audition --performance --duet --mode live --stream-name-a participant_A --stream-name-b participant_B --confirm-live-hardware --acquisition-output $take
```

跟随 A、B 提示按 Space 分段校准。到 ready 可用 V 检查眨眼、R 重采咬肌和眼电。两人完成后进入 performance，按 Q 停止，等程序退出再关闭 GUI。录制保存在 `$take`。

当前彩排、正式演出与重新映射统一读取 `config/performance.json`，它引用 `config/winter_sound.json` 的当前音乐规则。代码和 Python 环境都来自 `D:\sdd-sonification`。预演 A 持续演奏 Fmaj9 低和弦，B 用第一种弹法和固定速度演奏 Fmaj9 的单音。正式 A 使用全部六组和弦。

### 演出前试听和备用音色

照上面的命令启动就使用新版。A 的低和弦带风管的气音，B 仍是弓拉颤音琴。调整现场音量请用[完整彩排 MP3](../recordings/winter_pipe_20261221/04_Winter_1209.mp3) 或[同一版备用 WAV](../recordings/winter_pipe_20261221/04_Winter_1209.wav)，两份都保留演出音量。先听 4–10 秒的快速上行，再听 20–26 秒的空隙，确认两边都能听清。[短对照和听点](WINTER_TIMBRE.md#12-月-21-日演出试听)只供比较音色。

如果本场想用改动前的声音，在启动命令末尾加 `--performance-config .\recordings\winter_pipe_20261221\original.json`。这个文件是本机原版配置的副本，下一场省略参数就回到新版。程序在启动时读配置，演出中切换需要按 Q 退出、另建录制目录并重新校准，建议在校准前选好。

### 质疑对方

演出运行时，在本机另开一个 PowerShell，按发起人选一条运行。

```powershell
Set-Location -LiteralPath 'D:\sdd-sonification'
# A 按，B 留下一颗音
& .\.venv\Scripts\python.exe -m src.sdd.challenge --from A
# B 按，A 留下一颗音
& .\.venv\Scripts\python.exe -m src.sdd.challenge --from B
```

命令会显示目标声部和实际留下的频率。演出尚未发出目标声部的第一颗音时，会显示「声部未就绪」。打开多场演出时，在命令末尾加上 `--port` 和对应演出终端显示的数字。实时回放也能用同样的按钮。现场质疑会随录制保存。按录制时的设置回放或导出 WAV 会重演这些动作。使用 `--remap-performance` 时会跳过原来的质疑，实时回放时可以重新按按钮。

从声音引擎接受按钮起，目标声部持续 15 秒。中间再按会显示「沿用原结束时间」。两人能同时按，各自按自己的时间恢复。A 的和弦遇到偶数颗音时，取中间偏低的一颗。B 的琶音在音符之间时，延续最近实际发出的音。

要试听当前映射下的质疑效果，请按下方「用当前映射回放正式合奏，测试手机按钮」操作。等两个声部都响起后，A 按时听 B 的旋律收成单音，B 按时听 A 的低和弦收成单音。约 15 秒后，听目标声部恢复。

### 手机按钮

两部手机和 ThinkPad 连到同一个允许设备互访的 Wi-Fi。手机网页可以在候场时先开，跨彩排和正式演出持续使用。电脑上的音乐演出仍用本节开头的原命令启动。演出窗口和网页窗口都保持运行。

在另一个 PowerShell 启动网页服务。

```powershell
Set-Location -LiteralPath 'D:\sdd-sonification'
& .\.venv\Scripts\python.exe -X utf8 -m src.sdd.challenge_web
```

多网卡时可以先查地址，再指定演出网卡。例如本次 ThinkPad 的演出网卡是 `WLAN 2`。

```powershell
Get-NetIPAddress -AddressFamily IPv4 -AddressState Preferred | Format-Table InterfaceAlias,IPAddress
$wifi = (Get-NetIPAddress -InterfaceAlias 'WLAN 2' -AddressFamily IPv4 -AddressState Preferred).IPAddress
& .\.venv\Scripts\python.exe -X utf8 -m src.sdd.challenge_web --bind $wifi
```

A 手机打开「给 A 的链接」，B 手机打开「给 B 的链接」。网页只有一颗按钮。按钮上的倒数是自己对对方发出的质疑，自己的声部被收住时也可以发起质疑。重新亮屏或连回 Wi-Fi 后，按钮会重读电脑计时。候场中按下，如果目标还没有声音，按钮会短暂显示「声部未就绪」。同时运行多场音乐时，可在网页启动命令后加 `--audio-port` 和对应音乐终端打印的控制端口。

每次启动网页服务，使用这次终端打印的完整链接，包括地址和末尾的字符。先在两部手机打开「手机连通性检查」地址。看到「手机已连到 ThinkPad」后，再各自打开 A、B 的按钮链接。PowerShell 可用另一个检查地址。

```powershell
$health = Read-Host '粘贴网页终端本次打印的检查地址'
Invoke-RestMethod -Uri $health -TimeoutSec 5
```

音乐窗口按 Q 停止本场音乐。网页窗口按 Ctrl+C 停止手机服务。如果网页在后台运行，也可从检查窗口按进程号停止它。

```powershell
$web = Invoke-RestMethod -Uri $health
if ($web.service -eq 'sdd-challenge') { Stop-Process -Id $web.pid }
```

下次启动网页后使用新打印的两个链接。两场演出之间可以一直保留网页窗口，下一场声音启动后会重新连接。

### 正式演出流程

1. **三轮睁眼 → 闭眼。** 真人双人现场可以立即按空格标记第一轮睁眼。第一段要等预热和采样完成。刚开始连续收样时，通常约 32 秒得到第一份结果，再过约 2 秒才收齐两份。看到「尚未收到数据」先检查终端是否出现对应的 `A LSL` 或 `B LSL`，再查 GUI 的流名和两个启动按钮。看到 `P3/P4 ready` 表示本段收齐了最低数量，建议每段至少保持 15 秒再按空格。程序用 2 秒 EEG 窗检查每段数据和六通道的睁眼基线。首演的 alpha 分离判定与预演共用 P3/P4 的 1 秒功率窗，闭眼中位数须超过睁眼中位数的 1.10 倍。
2. **Alpha 预演。** 各自完成睁闭眼基线后，A 听自己的低和弦，B 听自己的弓拉颤音琴单音。此时 B 的弹法和速度固定，方便专心听明暗。明暗跟着当前这位后脑两路信号的强弱走，睁眼时也可能变亮。空格结束预演并开始身体校准。
3. **咬肌与 EOG。** 初段放松下颌、自然看前方，避免刻意眨眼。随后按文字完成三轮轻咬、放松。到 ready 按 V，在 4 秒内自然眨一次，比较 CH7 峰值和本人的触发线。可重复。若连续几次低于触发线，检查 CH7 上下两片的接触和差分设置，再按 R 重采。按空格继续。A 完成后轮到 B 重复相同步骤。
4. **演奏。** B 完成后按空格开始。先听低处连成一片的和弦（A），再听高处一颗一颗、带玻璃泛音的弓拉颤音琴（B）。两人各自的 alpha 继续改变自己声部的明暗。A 的咬肌控制换和弦的机会，B 的咬肌让自己的单音在 60–108 拍/分钟之间平滑加减速。A 眨眼，和弦在半秒内往下走再回来。B 眨眼，当下的单音短暂下探再回到原音，终端显示 `B tremble`。若刚好落在休止，终端显示「B 检测到眨眼」。A 的脑电短时失效时，B 沿用当前弹法，并继续响应自己的有效眨眼和咬肌。原 LSL 流暂停后继续发送可自动恢复，发布端被关闭重建时按 Q 后重新开一场。
5. **停止。** 在运行程序的窗口按 Q，或用 Ctrl+C。等终端打印 `DUET STOP`。当前真人双人入口保存 `music.wav`（进混音器前的音乐）、`conversation.wav`（内置话筒）和 `timeline.json`（阶段时间）。`association` 包含明暗试听、咬肌校准与等待，后两段正常没有音乐。用 `& $py -X utf8 .\ties_sync.py` 可选择 iPhone 原片和录音目录做同步。

### 用当前映射回放正式合奏，测试手机按钮

用 iPhone 提供个人热点时，开启「允许其他人加入」，让 ThinkPad 和 A、B 的手机连接这个热点。如果开热点的 iPhone 同时是其中一部控制手机，在这台 iPhone 的 Safari 里直接试本次的检查地址。两个手机都能打开检查页后再开始试听。

先按 Q 结束正在跑的旧回放，再在旧手机服务窗口按 Ctrl+C。连好热点后，在手机服务窗口运行以下命令。本机无线网卡名是 `WLAN 2`，启动时会读取它的新地址。

```powershell
Set-Location -LiteralPath 'D:\sdd-sonification'
$wifi = (Get-NetIPAddress -InterfaceAlias 'WLAN 2' -AddressFamily IPv4 -AddressState Preferred).IPAddress
& .\.venv\Scripts\python.exe -X utf8 -m src.sdd.challenge_web --bind $wifi
```

保持手机服务窗口打开。另开一个 PowerShell，从现有双人录制重算 EEG、眨眼和咬肌，用当前 `config/performance.json` 的和弦、琶音与音色实时演奏。

```powershell
Set-Location -LiteralPath 'D:\sdd-sonification'
$take = 'D:\sdd-first-live\recordings\duet_20261203_210438'
& .\.venv\Scripts\python.exe -X utf8 -m src.sdd.mapping_audition --performance --duet --mode replay --remap-performance --session $take
```

看到 `DUET REMAP PREP` 时等候程序静默重算原录制的校准。出现 `DUET REMAP PLAY` 后，直接从原录制第 675.8 秒的正式合奏起点按原速播。等听到两个声部，再分别按手机的「质疑对方」。A 的手机让 B 留单音，B 的手机让 A 留单音，各持续 15 秒。按 Q 停止音乐，在网页窗口按 Ctrl+C 停止手机服务。

重新映射启动时会显示 `sound/performance_winter.scd`、`winterGround` 和 `winterBowedArp`。两个入口共用的和弦、拍速、B 的音区和六种弹法参数见[声音配置](../config/winter_sound.json)。参考 MP3 的成因、现场手势和各层作用见[声音基准](WINTER_TIMBRE.md)。

### 按录制时的设置重放与核对

以下重算和回放命令只适用于含 `metadata.json`、`records.jsonl` 的旧录制或模拟录制。把 `$take` 设为该录制目录。新真人录制直接听 `music.wav`，没有可供重算的原始脑电。实时重放使用原时间轴，包含校准时段。按 Q 可提前结束实时播放。

```powershell
& $py -m src.sdd.mapping_audition --performance --duet --mode replay --session $take
& $py -m src.sdd.mapping_audition --performance --duet --mode replay --session $take --no-audio
$render = Join-Path $PWD "recordings/duet_render_$(Get-Date -Format yyyyMMdd_HHmmss)"
& $py -m src.sdd.mapping_audition --performance --duet --mode replay --session $take --render-performance --performance-output $render
```

`--no-audio` 快速核对软件输出，无需 LSL 或 SuperCollider。完整重放会生成 `verification.json`，WAV 导出另有 `duet.wav` 与 `manifest.json`。若该场只做到部分阶段，保存和重放仍以实际退出点为止。

## F1–F5 诊断与旧录音

`--performance --acquire-only` 用于静音检查双路输入，`--calibrate-participant A` 或 `B` 用于单人三轮睁闭眼标注。F2 旧录音沿用静音重放命令。F4 单人两态预演使用 `--performance --alpha-association`。见 [F2 分项验收](F2_ACCEPTANCE.md) 与 [F4 分项验收](F4_ACCEPTANCE.md)。

只用 `python -m src.sdd.mapping_audition` 这一个入口。从 `D:\sdd-sonification` 运行；每次开始和结束都会打印实际目录。目录已存在时生成 retry 新目录。

## 1. 先听声音，不用戴电极

```powershell
python -m src.sdd.mapping_audition --mode manual --association-check alpha --check-output reports/sdd_v1/association_checks/manual_alpha
```

24 秒明亮度低→中→高→低。眨眼检查将 alpha 换为 blink。咬肌速度见文末独立命令；旧 all 入口已停用。

## 2. 佩戴后自动提示、自动录制

已有布局：CH5=P3、CH6=P4、CH7=垂直 EOG、CH8=咬肌 EMG；SRB2 耳夹参考，BIAS。CH1–CH4 本轮可关闭或为零。接线记录已经按项目事实填入 `config/association_montage.local.json`；只需核对本次实际启用状态与文件列明的少数未记录细节，再将 `confirmed` 改为 true。不要重新填写整份空模板。

```powershell
python -m src.sdd.mapping_audition --mode live --association-check alpha --stream-name obci_eeg1 --confirm-live-hardware --montage config/association_montage.local.json --check-output reports/sdd_v1/live_sessions/association_alpha
```

使用实际 LSL 名称。按提示完成校准、正式验证和朗读，约 7–8 分钟加启动/等待时间。无需数字键或 V；Q 停止。中途切换、暂停、重置或持续断流会终止为 INCOMPLETE，已有数据仍保存。

blink 和 jaw 只显示终端文字，不播语音。

## 3. 先无声检查，再从同一份 raw 重放

将下面的 `--session` 换成上一步实际打印的目录，包括可能的 retry 后缀。

```powershell
python -m src.sdd.mapping_audition --mode replay --association-check alpha --inspect --session reports/sdd_v1/live_sessions/association_alpha --check-output reports/sdd_v1/association_checks/inspect_alpha

python -m src.sdd.mapping_audition --mode replay --association-check alpha --session reports/sdd_v1/live_sessions/association_alpha --check-output reports/sdd_v1/association_checks/replay_alpha
```

重放会从原始样本重新滤波和校准，自动选择有效阶段并在录音末尾停止。不用猜 start/duration。它打印录制时和当前的代码/声音版本；无法使用的通道明确跳过。

也可以用 `--start 21 --duration 7` 只听 raw 时间轴的 21–28 秒；截取前仍用完整 raw 重算校准。终端每秒显示 `PLAYHEAD raw=...s`，眨眼响度事件显示 `BLINK raw=...s`。时间零点是第一条原始样本，不是命令启动或重放启动时刻。记录保存的是 raw 和控制事件，重放是用合成器重新生成声音，没有混入原来的语音播报；它不是现场音频文件。`INCOMPLETE` 的有效片段也能重放。

```powershell
python -m src.sdd.mapping_audition --mode replay --association-check blink --session reports/sdd_v1/live_sessions/blink_live_retry01 --start 21 --duration 7 --check-output reports/sdd_v1/association_checks/replay_blink_excerpt
```

上述 alpha 命令可换为 blink；jaw 的参数见文末。旧 alpha 录音只适合 alpha：

```powershell
python -m src.sdd.mapping_audition --mode replay --association-check alpha --session reports/sdd_v1/live_sessions/alpha_open_closed_20261011_04_retry01 --check-output reports/sdd_v1/association_checks/replay_old_alpha
```

## 看什么结果

输出目录的 `association_check_summary.json` 记录各项 COMPLETE / INCOMPLETE / UNAVAILABLE、数据覆盖与缺失、无效原因、校准范围、控制贴顶比例、实际音乐参数和眨眼候选时间。提示次数不是动作次数；没有真人动作标注，就没有“检测准确率”。

raw、特征、提示和实际控制在同一份记录里可对时。语音起播未实测，记 unknown。COMPLETE 只说明流程走完，不说明关联、听感或舒适度通过。

默认 brightness 参数与 alpha 算法保留。作者认可对比度，但持续最亮约 20 秒仍刺耳。完整三路组合尚未完成。

详细接线、算法、时间和开发工具解释见 [技术记录](TECHNICAL_NOTES.md)。

现有五候选手动菜单与 `--alpha-check-output` 保持兼容。旧 demo 和归档说明已删除，日常只使用本文的统一入口。

## 咬肌 speed

同一 performance 引擎支持 A 选弦、B 逐音及 B 固定五秒选组。以下检查使用固定等概率 EEG；CH8 只改速度。`--parts A` / `B` 可隔离角色。

```powershell
python -m src.sdd.mapping_audition --performance --association-check jaw --mode manual --parts duet --render-performance
python -m src.sdd.mapping_audition --performance --association-check jaw --mode live --parts A --stream-name-a participant_A --confirm-live-hardware
python -m src.sdd.mapping_audition --performance --association-check jaw --mode replay --parts B --session D:/sdd-sonification/reports/sdd_v1/live_sessions/jaw_live --render-performance --performance-output reports/sdd_v1/f3_selection/jaw_recording
```

实时检查按文字依次等待滤波、放松、三轮轻咬/放松，校准达到门槛后发声；Q 退出。双路检查用 `--parts duet --stream-name-a participant_A --stream-name-b participant_B`；双方独立校准和速度。记录保存在输出目录的唯一 raw 子目录，含身份、校准标记和原始八列。当前 raw 重算入口只支持原单人 A 记录，双路新记录尚未接入该重算入口。

手动输入为 0–8 秒放松、8–16 秒活动、16–24 秒放松。导出的 before.wav 是同样输入但将 J 固定为 0 的对照；after.wav 应用 J。保持音量一致，听 9–15 秒 B 的密度增加、A 的选弦机会增多，17–23 秒逐渐放缓。两版增益、音色、包络、混响相同；重叠发音增加会自然提高混音能量，没有咬肌→振幅控制。真实 jaw_live 的原始记录状态为 INCOMPLETE，只使用已成功校准的有效片段，不能据此声称整场真人通过。

验证：102 项测试通过；手动与真实 raw 对照为 48 kHz 双声道、无削波、尾部静音。合成八列输入通过真实音频服务器的实时校准、发声及清理；真人佩戴延迟和主观听感待验。旧 reports 下临时试听脚本已删除，复用现有模块与唯一 CLI。
