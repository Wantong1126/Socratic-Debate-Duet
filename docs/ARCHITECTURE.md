# Sonification architecture

The project keeps one linear responsibility chain. New harmonic work should extend these boundaries instead of creating another acquisition or preprocessing pipeline.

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

## Current entry points

- F2 input check: `python -m src.sdd.mapping_audition --performance --acquire-only --mode live/replay ...`. `duet_acquisition.py` reuses shared LSL selection, independent `ControlSession` instances, and existing recorder/replay. It records raw inputs and quality without starting audio. Manual calibration and phase routing remain pending; see [acceptance](F2_ACCEPTANCE.md).
- Daily use: `python -m src.sdd.mapping_audition --association-check all ...`.
- Original mapping-audition menu and `--alpha-check-output` remain supported.
- Audio development tools: `scripts/dev/`; see its README for two explicit uses.
- Only the five current Synth/receiver/preset files remain in `sound/`.

Obsolete demos, alternate acquisition paths and their tests/docs/configs are
deleted, not wrapped or archived in the worktree. Git retains committed history.
Do not duplicate LSL discovery, filtering, calibration or OSC schemas. User-facing
instructions and technical facts are in LISTENING_GUIDE.md and TECHNICAL_NOTES.md.

## F1 双声部音乐基础补充（2026-11-16）

现有 `mapping_audition` 入口通过 `--performance --mode manual` 调用 `performance.py`。`PerformanceEngine` 为 A/B 维护独立 `ParticipantState`，输出标准 scsynth 控制消息；实时 `Score.play` 和 NRT `Score.recordNRT` 使用同一组消息与 SynthDef 工厂，没有独立演示合成器。该固定控制诊断还没有接入双流采集，原有单人架构章节仍描述旧模式。

`config/performance.json` 列出 A/B 各六组五声音阶 MIDI、频谱端点、包络与固定诊断速度。两个参与者对应两个 Synth；每个 Synth 内部 A/B bank 仅供换音交叉淡化，不能视作参与者。A 普通换弦不重启持续生命包络；B 使用独立短起落包络与主机逐音时钟。现有 harmonic-field 核心仅在 `performanceBandlimited` preset 下启用逐泛音带宽保护和逐音包络，旧录音路径保留。频谱变化与后级增益分开；没有自主 LFO 或 jaw→colour/amplitude 映射。

实现顺序与边界以 [实施清单](IMPLEMENTATION_PLAN.md) 为准；声音、验证与试听命令见 [F1 验收](F1_ACCEPTANCE.md)。
