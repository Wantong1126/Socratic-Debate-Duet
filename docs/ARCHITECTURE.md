# Sonification architecture

## 正式双人演出

1. `src/sdd/mapping_audition.py` 解析命令，`duet_performance.py` 管理现场、校准、录制和回放。启动步骤见[操作指南](LISTENING_GUIDE.md)。
2. `duet_acquisition.py` 接两路原始流。`duet_signals.py` 和 `duet_calibration.py` 配合共享 EEG 处理和个人校准。输入设置见 `config/association_check.json` 和 `config/live_eeg.toml`。
3. `config/performance.json` 引用 `config/winter_sound.json`。`performance.py` 和 `winter_motives.py` 决定和弦、弹法和时间。`duet_audio.py` 把现场指令发给 SuperCollider，由 `sound/performance_winter.scd` 和弓拉颤音琴采样发声。
4. `--remap-performance` 用当前配置重算原始数据，保留录制角色与种子，跳过原手机质疑。普通回放使用录制配置。旧音源兼容入口为 `sound/old/performance_winter.scd`。
5. `sound/winter_demo.scd` 和 `sound/winter_arp.scd` 用于独立演示。手机网页按需另开。测试、开发脚本、历史报告和试听 MP3 都不驱动现场。

## 单项诊断和共享处理模块

```text
LSL / acquisition
  -> EEG preprocessing
  -> feature extraction
  -> normalization / mapping
  -> OSC protocol
  -> SuperCollider instrument
```

| Responsibility | Current canonical files | Status and boundary |
|---|---|---|
| LSL / acquisition | `src/window_engine.py`, `src/sdd/mapping_audition.py:connect_live` | Shared connection to the existing eight-channel raw LSL stream. Association checks do not create a second acquisition system. |
| EEG preprocessing | `src/eeg_preprocessing.py` | Stateful causal filtering and same-channel invalid-sample repair. |
| Feature extraction | `src/eeg_control_session.py`, `src/eeg_control_features.py`, `src/sdd/audition_features.py`, `src/sdd/association_features.py` | Shared causal EEG core, approved posterior alpha, and independent raw EOG/EMG branches. Runtime code never imports an experiment/demo. |
| Normalization / mapping | Calibration in `src/eeg_control_features.py`, `src/sdd/audition_features.py`, `src/sdd/association_features.py`; sound mapping in `src/sdd/music_mapping.py` | Each input has its own calibration; current independent checks change only their owned music parameter. |
| OSC protocol | `src/sonification/protocol.py`, `src/sdd/music_mapping.py`, `src/sdd/blink_protocol.py` | Existing nine-value frames/voicing, music controls and finite blink events have separate validation and timing. |
| SuperCollider instrument | `sound/eeg_organism_v2_receiver.scd`, `sound/eeg_harmonic_field_v2_core.scd`, `sound/music_audition_control.scd`; presets in `sound/eeg_harmonics_manual_config.scd`, `sound/eeg_harmonics_preset_support.scd` and `config/eeg_organism_v2.scd` | One persistent harmonic Synth; receiver/watchdog/stop still own its lifetime. The old-named preset files are current dependencies, not old demos. |

`src/sdd/association_check.py` owns protocol stages, prompt timing, recording,
summary and raw-recomputation playback. `src/sdd/music_mapping.py` owns continuous
sound controls; `src/sdd/blink_protocol.py` owns the finite event extension.
Processing config stays in metadata.config; sound config is separate.

## Formal duet

```text
Two explicit LSL bindings / recorded raw
  -> DuetSignals (one instance per person: EEG, P3/P4, EOG, EMG)
  -> DuetPerformance (eyes, alpha preview, body calibration, performance, stop)
  -> PerformanceScheduler + PerformanceEngine (music clocks, holds, pitch events)
  -> time-tagged scsynth messages / the same Winter synths in NRT
```

`mapping_audition --performance --duet` uses this chain for live and raw replay. `duet_acquisition.py` handles stream selection and causal EEG frames. `duet_signals.py` decides quality and prepares independent inputs using `PosteriorAlpha`, `BodyProcessor`, and personal EEG baselines. `duet_performance.py` owns stage transitions, calibration evidence, and clock-stamped recording. In preview, it opens one sustained association pad for the active participant and enables only their alpha mapping.

`PerformanceScheduler` handles A's integrated selection clock, B's five-second selection clock, B's integrated note clock, and the formal A/B health table. `PerformanceEngine` owns voicing, independent selection RNGs, the drift handoff, and tremble return. Winter uses the same SynthDef for real-time and offline audio. Per-voice sensor mute is distinct from the audio process heartbeat and shutdown fade in `duet_audio.py`.

The live writer records raw samples with original LSL stamps and per-inlet mapped times, operator actions, and logical ticks. Replay feeds those inputs through the same stage, feature, scheduler, and engine code, then checks the regenerated decisions and OSC commands against the recorded outputs. Replay uses the session's processing and music settings and seed.

## Diagnostics

- F2 input check: `python -m src.sdd.mapping_audition --performance --acquire-only --mode live/replay ...`. It records raw and quality without starting audio. Live single-person manual eye calibration is available in this entry point. [F2 acceptance](F2_ACCEPTANCE.md)
- F1/F3/F4/F5 music checks use the same `performance.py` and Winter instrument. Older individual `--association-check alpha` and `--association-check blink` recordings use the legacy single-person engine.
- Original mapping-audition menu and `--alpha-check-output` remain supported.
- Audio development tools: `scripts/dev/`; see its README for two explicit uses.

Obsolete demos, alternate acquisition paths and their tests/docs/configs are
deleted, not wrapped or archived in the worktree. Git retains committed history.
Do not duplicate LSL discovery, filtering, calibration or OSC schemas. User-facing
instructions and technical facts are in LISTENING_GUIDE.md and TECHNICAL_NOTES.md.

## F1 双声部音乐基础补充（2026-11-16）

现有 `mapping_audition` 入口通过 `--performance --mode manual` 调用 `performance.py`。`PerformanceEngine` 为 A/B 维护独立 `ParticipantState`，输出标准 scsynth 控制消息；实时 `Score.play` 和 NRT `Score.recordNRT` 使用同一组消息与 SynthDef 工厂，没有独立演示合成器。该固定控制诊断还没有接入双流采集，原有单人架构章节仍描述旧模式。

正式双人路径的声音参数共用 `config/winter_sound.json`。A 的脑区选和弦，B 的脑区选弹法。B 的音符取自当时 A 的和弦，各人的咬肌调自己的速度。Python 先生成有时间戳的音乐指令，再交给两台 Winter 乐器发声。实时与离线导出使用同一份指令。同一乐器内部的两个音高缓存用于平滑换音。[当前映射表及入口](WINTER_TIMBRE.md)

实现顺序与边界以 [实施清单](IMPLEMENTATION_PLAN.md) 为准；声音、验证与试听命令见 [F1 验收](F1_ACCEPTANCE.md)。
