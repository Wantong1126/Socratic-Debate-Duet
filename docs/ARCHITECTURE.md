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

- Daily use: `python -m src.sdd.mapping_audition --association-check all ...`.
- Original mapping-audition menu and `--alpha-check-output` remain supported.
- Audio development tools: `scripts/dev/`; see its README for two explicit uses.
- Only the five current Synth/receiver/preset files remain in `sound/`.

Obsolete demos, alternate acquisition paths and their tests/docs/configs are
deleted, not wrapped or archived in the worktree. Git retains committed history.
Do not duplicate LSL discovery, filtering, calibration or OSC schemas. User-facing
instructions and technical facts are in LISTENING_GUIDE.md and TECHNICAL_NOTES.md.
