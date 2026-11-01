# Single-person association check implementation and verification — 2026-10-12

The existing `src.sdd.mapping_audition` entry now supports
`--association-check alpha|blink|jaw|all --check-output PATH` in manual, live and
raw replay modes, including receiver-free `--inspect`. The implementation reuses
the existing LSL connection/metadata validation, `SessionRecorder` eight-channel
raw format, sample timestamp policy, isolated receiver startup/cleanup, speech
worker, `SessionRuntime`, `MusicMapping` and persistent participant-A Synth.
No second acquisition source or instrument was introduced. The legacy entry and
`--alpha-check-output` remain available.

## Computation and evidence boundary

- Alpha calls the existing `EnergyProcessor(..., 'posterior_alpha')`; its causal
  filters, P3/P4 quality requirements, Welch power, calibration and EMA are
  unchanged. The approved brightness config is unchanged: low
  `[0.95, 0.05, 0.006, 0.001]`, high `[0.30, 0.85, 0.80, 0.38]`, x³ after the
  existing music EMA. Unused zero CH1–CH4 do not gate the selected channels.
- Jaw has its own raw CH8 stateful SOS branch (20–90 Hz, notch 50 Hz), latest
  250 ms RMS and configurable initial 250 ms smoothing. Valid relax and light-bite
  data fit the frozen range; minimum active/rest ratio and absolute span reject
  passive-noise-only or degenerate calibration. Validation bite/relax and
  normal/emphasized reading are separate recorded phases. This describes muscle
  activity, not emotion.
- Blink has its own raw CH7 stateful 0.5–10 Hz branch. A personal rest baseline
  supplies threshold levels; absolute per-sample threshold entry/exit, duration
  bounds, refractory timing and rearming after exit generate candidate events.
  Two-second EOG RMS is not used to identify an event. Candidate validity and
  rejection reasons are recorded. The defaults are initial settings requiring
  actual participant checks, not a demonstrated accurate classifier.
- Each accepted candidate sends one separate finite OSC envelope to the original
  Synth: target, session, event ID, sequence, completion-to-send age, dip/rebound
  dB, dip/rise/return times. Default envelope is -2 dB then +0.5 dB then 0 dB,
  lasting 0.40 s. It bypasses brightness EMA and 4 Hz state selection. Receiver
  checks identity, age ≤0.5 s, deduplication, sequence and parameter limits.
  Phase exit/loss cancels it; original stop/watchdog still owns node lifetime.
  Nine-value frame and existing music v1/v2 compatibility are retained.

`all` is sequential independent validation, not simultaneous three-way modulation.
Prompt markers never create physiological controls. Calibration interruptions
reset and restart the current calibration; formal sustained loss/reset or operator
switch/pause/stop produces INCOMPLETE and saves existing raw/evidence. Flat body
channels produce UNAVAILABLE and no feedback. Repeat outputs preserve previous
directories and create retry siblings.

`metadata.config` is processing configuration, sound configuration remains
separate. Actual confirmed montage, LSL metadata, processing/sound/code hashes,
calibration rules/ranges, raw acquisition quality, task/prompt times, features,
events and sent controls are saved. New task boundaries include raw sample
indexes so live/replay remain identical across packet jitter and chunk boundaries.
Original LSL sample time is separate from JSONL write time. Text-display/voice
queue times are measured; speech onset is unknown. Legacy alpha prompt timing
can only be estimated from receive-time/raw offset and is labelled accordingly.

Summaries describe coverage, missing time, invalid reasons, preserved calibration
history, amount distributions, actual sent parameter ranges and top fractions,
plus blink prompts/candidates/times. Prompt counts are not actual action counts;
there are no accuracy claims without real action annotations. COMPLETE only
describes a finished protocol, not comfort, self-association or debate performance.

## Executed verification

- Related Python regression suite: **83 tests passed** across mapping audition,
  association check, session, sonification v2, live EEG and EEG control. Tests use
  temporary, explicitly test-only synthetic data for algorithm assertions; they
  supply no participant evidence. Coverage includes chunk invariance; exact reuse
  of alpha; zero body channels; non-finite samples/gaps; frozen active jaw range;
  blink duration/rearming/deduplication; marker independence; replay clipping;
  repeated outputs; confirmed montage requirements; and a live-loop test inlet
  that records, recomputes and aborts on midstream loss.
- Existing `python -m scripts.verify_mapping_runtime` passed on installed Windows
  sclang/scsynth: existing music protocol validation, watchdog, persistent node and
  stop/release remain intact.
- New `python -m scripts.verify_association_runtime` passed on the actual muted
  receiver: duplicate accepted once, seven invalid packets rejected, cancel
  accepted, blink events did not refresh the watchdog, exactly one original Synth
  persisted, and the final node tree contained no participant Synth.
  Evidence: `association_validation/receiver/result.json` and local receiver log.
- Full **manual all, 24 seconds each** ran through the actual receiver, output
  muted. Three demonstration phases completed, six manual envelopes accepted,
  no human raw was created, final Synth released. Evidence:
  `association_validation/manual_all_24s/association_check_summary.json`, metadata
  and local controls/receiver logs. This is a runtime check, not listening approval.
- The real old `alpha_open_closed_20261011_04_retry01` recording was inspected from
  raw: alpha retained its recorded COMPLETE status; blink reported `CH7 flatline`
  and jaw `CH8 flatline`, both UNAVAILABLE. No replacement signals were used.
  Evidence: `association_validation/legacy_alpha_inspect_retry01/association_check_summary.json`
  (repeated inspection preserved the first output).
- Unified raw replay on that same real recording automatically selected the first
  valid eyes-open stage (approximately 51.83–71.69 s). A two-second muted playback
  followed by Q verified early-stop cleanup and released the actual receiver node.
  Evidence: `association_validation/legacy_alpha_replay_stop/association_check_summary.json`
  and its local receiver/control logs. The original acquisition outcome and
  `playback_stopped_early=true` are separate; a full three-relation real replay is
  unavailable because that recording has no EOG/EMG.

## Measured brightness/colour combination boundary

`python -m scripts.verify_association_combination` rendered the actual SynthDef
at colour 0, 0.5, 1, 1.5 and 2, each with approved low/high brightness endpoints,
identical notes, and dry core output. The FFT comparison used 9–11 s after
settling, with each magnitude spectrum normalized to unit L2 norm.

| Colour | Low/high brightness spectral distance | Brightness branch weight |
| --- | ---: | ---: |
| 0 | 0.601364 | 1 |
| 0.5 | 0.328331 | 0.5 |
| 1 | 0 | 0 |
| 1.5 | 0 | 0 |
| 2 | 0 | 0 |

Evidence: `association_validation/combination_scan/result.json`; ten WAV renders,
OSC scores, generating SC script and render log are retained locally. The dry
override exists only in this analysis score; performance sound settings were not
modified. These are spectrum measurements, not human discrimination scores.

This verifies the proposed obstruction: at colour ≥1 the current `Mix(groups)`
coefficient is zero and the fixed-spectrum colour wavetables mask brightness.
The smallest proposed future change is to split each colour palette into the same
four harmonic-group buffers and apply `musicGroups` within every palette before
normalization and colour interpolation. Preserve the independent audition
endpoints and verify renders plus actual listening before adoption. **That repair
has not been applied; simultaneous three-way control is not declared complete.**

## Next participant acceptance

Actual Windows software/receiver and offline rendering were available and tested.
No new worn-electrode LSL session or human blink/jaw ground-truth assessment was
performed. The author previously approved manual and real-alpha contrast; sustained
maximum brightness around 20 s sounded harsh and **comfort has not passed**.
No timbre endpoint, alpha calibration, other mapping, duet or reimagination tuning
was performed here.

1. Connect/enable CH5=P3, CH6=P4, CH7=vertical EOG and CH8=jaw/masseter EMG. Record
   actual electrode positions and +/- inputs, reference/SRB settings and BIAS in a
   confirmed local montage file; verify raw/uV LSL. CH1–CH4 may be zero.
2. Use manual all at a comfortable playback level to check the sound excursion
   and the finite blink envelope, separately recording audibility and comfort.
3. Run live all using the guide command, follow automatic prompts, and retain the
   actual printed output path. Compare candidate times to independently annotated
   real blinks; include the no-voluntary-blink control. Check jaw relax/active range
   and normal/emphasized reading as muscle-feedback observations.
4. Inspect and replay that exact raw directory. Review invalid reasons/coverage,
   frozen ranges/top fractions and whether each independent sound change is heard.
   Stop if necessary; an interrupted trial remains INCOMPLETE. Only after these
   checks study voice self-recognition or music-supported reimagination in debate.

Runnable manual/live/inspect/replay and individual-selection commands are in
`docs/LISTENING_GUIDE.md`.
