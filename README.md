# Socratic Debate Duet（SDD）

正式双人入口使用 `python -m src.sdd.mapping_audition`。两人完成睁闭眼基线后，轮流用自己的声部试听 alpha 带来的明暗变化。A 听低和弦，B 听弓拉颤音琴单音。正式演奏中，两人的声部各自随本人的 alpha 渐亮渐暗。退出会保存双路原始数据、阶段和音乐事件。

```powershell
$take = Join-Path $PWD "recordings/duet_$(Get-Date -Format yyyyMMdd_HHmmss)"
python -m src.sdd.mapping_audition --performance --duet --mode live --stream-name-a "participant_A" --stream-name-b "participant_B" --confirm-live-hardware --acquisition-output $take
# 按 Q 停止后，在同一 PowerShell 运行
python -m src.sdd.mapping_audition --performance --duet --mode replay --session $take
```

本机 A（你）接 COM3，用 OpenBCI GUI v6.0.0-beta.1 发布 `participant_A`。B（受邀者）接 COM4，用 v5.0.8 发布 `participant_B`。使用唯一的 source ID 时，可以改用 `--source-id-a` 和 `--source-id-b`。校准按键、停止、录制位置、无声核对与 WAV 导出见 [操作指南](docs/LISTENING_GUIDE.md)。需求、软件验收和现场待验项见 [需求基准](docs/REQUIREMENTS.md) 与 [实现清单](docs/IMPLEMENTATION_PLAN.md)。

## 诊断与单人练习

F1 固定音乐控制、F2 静音采集和标注、F3 概率/速度、F4 单人两态预演、F5 手动手势仍可独立检查。旧单人 raw 继续通过原诊断命令重放。见 [F1 验收](docs/F1_ACCEPTANCE.md)、[F2 分项验收](docs/F2_ACCEPTANCE.md)、[F4 分项验收](docs/F4_ACCEPTANCE.md) 与 [操作指南](docs/LISTENING_GUIDE.md)。

| 单项诊断 | 声音变化 | 当前边界 |
| --- | --- | --- |
| CH5/CH6 的 P3/P4 alpha | 连续明亮度 | 已有真人录音；对比度认可，持续最亮仍刺耳 |
| CH7 垂直 EOG 的眨眼候选 | 一次短暂响度下凹、回弹 | 代码已接通，真人候选可靠性待检验 |
| CH8 咬肌强度 | A 选弦速率 / B 逐音速率 | 复用个人校准；手动、真实 raw 重算和实时入口已接通，真人待验 |

从项目根目录运行最短的试听：

```powershell
python -m src.sdd.mapping_audition --performance --mode manual --association-check jaw --parts B
```

每项 24 秒。真人采集、无声检查和同份 raw 重放命令见操作指南。`--alpha-check-output` 命令保留。默认声音继续使用已认可的 brightness contrast 配置。

当前目录只需认这些：

| 位置 | 放什么 |
| --- | --- |
| `src/sdd/` | 当前流程、特征、raw 记录/重放和音乐映射 |
| `src/eeg_control_session.py`、`src/eeg_preprocessing.py` | 共享因果 EEG 处理，不再藏在 demo 文件里 |
| `src/sonification/`、`sound/` | 协议、持续声部、receiver 和既有音色资源 |
| `config/` | 处理规则、声音参数和已填事实的接线记录 |
| `tests/` | 自动检查；不是参与者需要做的动作 |
| `scripts/dev/` | 两个开发工具：检查声音接收/退出；检查音色是否盖掉明亮度 |
| `reports/sdd_v1/live_sessions/` | 真人 raw，保留原路径和数据 |
| `reports/sdd_v1/association_validation/` | 最近一次统一检查的验证证据 |
| `recordings/` | 保留的声音参考，属于数据，不是程序入口 |

当前双人演奏和演示共用 Winter 声音设置。旧录制所用的兼容合成器放在 `sound/old/`。彩排重新映射的命令和试听说明见[操作指南](docs/LISTENING_GUIDE.md)，每个声部的音源、音高和触发关系见[声音基准](docs/WINTER_TIMBRE.md)。
