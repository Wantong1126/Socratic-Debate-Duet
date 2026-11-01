# Current listening guide – 2026-10-12

## Unified single-person association check

This is pre-performance practice: learning how one's activity changes one's
continuous sound. It does not identify emotion, thought or reflection, and does
not implement a two-person duet. `all` runs alpha, blink and jaw **sequentially**;
only the current relationship controls sound. No number keys or V are needed.
Q stops. A switch, pause or reset ends the check as INCOMPLETE.

Run these commands from `D:\sdd-sonification`. Omit `--config` to use the approved
`mapping_audition_brightness_contrast.json`. Old commands, including
`--alpha-check-output`, remain available. Each invocation prints its actual output
path at startup and shutdown; an existing path is preserved and a `_retry01`,
`_retry02`, … sibling is created.

**Manual all, 24 seconds per relationship (72 seconds total):**

```powershell
python -m src.sdd.mapping_audition --mode manual --association-check all --check-output reports/sdd_v1/association_checks/manual_all
```

Alpha and jaw demonstrate continuous low → middle → high → low. Blink demonstrates
explicitly manual finite loudness dips/rebounds every four seconds, beginning at
two seconds. No human raw is created and this does not establish physiological
association. `--check-seconds 24` is optional; stage duration is in
`config/association_check.json`. `--duration`/`--start` belong to the legacy player
and are rejected here.

**Before live:** enable CH5=P3, CH6=P4, CH7=vertical EOG, CH8=jaw/masseter EMG in
the OpenBCI GUI and check raw/uV LSL. CH1–CH4 may be unused/zero. Each branch checks
only its own required channels. Record the actual electrode positions, positive/
negative input connections, per-channel reference/SRB settings and BIAS connection.
The old alpha recording has zero CH7/CH8 and supplies no EOG/EMG evidence.

Copy `config/association_montage.example.json` to
`config/association_montage.local.json`. Replace every required `REPLACE` field
with the actual wiring, edit enabled channels to match the GUI, and set
`confirmed` to true after checking. The example is deliberately unconfirmed;
it does not prescribe or certify an already-connected body montage.

**Live all, automatic prompts and raw recording:**

```powershell
python -m src.sdd.mapping_audition --mode live --association-check all --stream-name obci_eeg1 --confirm-live-hardware --montage config/association_montage.local.json --check-output reports/sdd_v1/live_sessions/association_all_20261012
```

Use the actual LSL stream name. The actual path may receive a retry suffix.
The configuration records the default order, all durations and repetitions:

| Check | Personal calibration | Formal check | Owned sound parameter |
| --- | --- | --- | --- |
| alpha | Existing 30 s settling + 2 s window + 20 s valid personal baseline | Three 20 s eyes-open / 20 s eyes-closed rounds | Existing brightness, approved endpoints and x³ after 0.9 s music EMA |
| blink | Independent 0.5–10 Hz causal branch; 5 s settling, 10 s valid rest baseline | Four single/interval prompt pairs, then 20 s no-voluntary-blink control | One finite -2 dB dip / +0.5 dB rebound per valid candidate |
| jaw | Independent 20–90 Hz + 50 Hz notch; 3 s settling, 10 s relax, three 2 s light bite / 4 s relax pairs | Three bite/relax pairs; normal and emphasized reading, 20 s each | Existing continuous sound colour |

Allow approximately 7–8 minutes plus receiver startup and any calibration wait.
The display reports the current phase, elapsed time, alpha valid-baseline progress,
body calibration range and invalid reason. Voice is queued on the existing
independent speech worker; actual text/queue times are recorded, actual speech
onset is **unknown**. Markers label instructions, never trigger feedback.

Jaw uses the latest 250 ms RMS and freezes a personal range fitted from valid
relax and light-bite data. The active range must exceed both the configured minimum
span and rest/active ratio; quiet noise alone cannot establish it. Reading observes
muscle feedback during speech and does not classify expressive emotion. Blink
uses absolute filtered sample excursions, baseline-derived enter/exit thresholds,
duration bounds and a refractory interval. These are initial candidate settings,
**not a validated blink classifier**. Prompt counts are not actual action counts.

Flat, non-finite or saturated required channels are unavailable/invalid. Large
timestamp gaps reset the affected filters, windows, calibration and event state.
Known GUI packet interpolation below 100 ms is retained in original sample order;
it is not repaired into invented raw samples. During calibration, an interruption
restarts the current calibration. After formal validation starts, sustained loss
or a reset ends the trial as INCOMPLETE and preserves everything recorded so far.

**Inspect the saved recording, no receiver or audio:**

```powershell
python -m src.sdd.mapping_audition --mode replay --association-check all --inspect --session reports/sdd_v1/live_sessions/association_all_20261012 --check-output reports/sdd_v1/association_checks/inspect_all
```

**Replay all from the same raw, choosing recorded valid stages automatically:**

```powershell
python -m src.sdd.mapping_audition --mode replay --association-check all --session reports/sdd_v1/live_sessions/association_all_20261012 --check-output reports/sdd_v1/association_checks/replay_all
```

Use the actual printed live directory in `--session`. Replay recalculates from raw
with the recorded analysis/calibration rules, prints original/current code and
sound versions, uses current sound configuration, follows recorded stage labels,
and stops at the raw recording's end. It does not use saved amounts as input.
Unavailable relationships are skipped with their channel/reason, without fake sound.

For any of these commands replace `all` with `alpha`, `blink` or `jaw` to select
one relationship. For the successful old alpha recording:

```powershell
python -m src.sdd.mapping_audition --mode replay --association-check alpha --session reports/sdd_v1/live_sessions/alpha_open_closed_20261011_04_retry01 --check-output reports/sdd_v1/association_checks/replay_old_alpha
```

No guessed start/duration is required. Selecting blink/jaw on that recording
reports CH7/CH8 flatline; no receiver is started if there is nothing valid to play.
Legacy marker timing is explicitly an approximation based on raw/receive offset;
new recordings use raw sample indexes and sample-clock times for exact phase
boundaries even when LSL packet timestamps backtrack slightly.

`metadata.config` remains the actual processing configuration; sound config is
separate. `records.jsonl` holds original eight-channel raw/LSL, acquisition quality,
task markers, features and quality, personal calibration, candidate events and
sent music controls. Feature/event payloads include original LSL time; JSONL `t`
is write/receive time, never presented as sampling time. Inspect/replay writes
`recomputed_features.jsonl`, candidate events, version comparison and sent controls.
`association_check_summary.json` reports per-check COMPLETE/INCOMPLETE/UNAVAILABLE,
per-stage raw/valid coverage and missing time, invalid reasons, calibration ranges,
amount distribution, actual sent parameter ranges/top fractions and blink prompt/
candidate times/counts. COMPLETE is protocol completion; counts are not accuracy;
sent parameters do not establish listening, comfort or association success.

The blink event OSC extension is `/sdd/blink/v1/event` with target A=0, session,
event ID, increasing sequence, completion-to-send age (0–0.5 s), dip/rebound dB,
dip/rise/return seconds. Receiver rejects duplicates/stale/out-of-range messages.
`/sdd/blink/v1/cancel` (target, session) disables the envelope on phase exit/loss;
the original stop and frame watchdog release/fade the original persistent node.
The nine-value frame and existing music v1/v2 packets are unchanged.

Three-way simultaneous modulation is **not complete**: actual SynthDef rendering
confirmed that colour ≥1 replaces the brightness group mix with fixed palette
spectra. See `reports/sdd_v1/association_check_20261012.md` for measured scan results,
validation performed and the smallest proposed future repair. No palette rewrite
or alpha/brightness tuning was made in this task. The author's contrast approval
stands; sustained maximum brightness around 20 s remains harsh and comfort has
**not passed**.

## Default brightness contrast audition — 2026-10-11

The default configuration is now `config/mapping_audition_brightness_contrast.json`
for the existing manual, replay and live commands. Use
`--config config/mapping_audition.json` to select the unchanged original configuration
for comparison. The new configuration uses low harmonic-group
weights `[0.95, 0.05, 0.006, 0.001]` and high weights
`[0.30, 0.85, 0.80, 0.38]`. After the existing 0.9-second EMA, the continuous
position `x` becomes `x ** 3` before interpolation between these endpoints.
Thus x=0.5 produces a position of 0.125, making the middle darker and concentrating
more change near the high end. These are reference positions, not three discrete
states. Alpha measurement, calibration, OSC fields and the SynthDef are unchanged.
The SynthDef retains its existing group-energy normalization and limiter;
perceived loudness and comfort still require listening on the actual receiver.

Compare manual old/new first, then replay the same successful recording
`alpha_open_closed_20261011_04_retry01` at `--start 53 --duration 118`.
The contrast curve cannot recover alpha values already clamped to 1. Record
audibility and comfort separately; neither is established by a numerical test.

Author listening record (2026-10-11): the project author approved the contrast
in both manual audition and real posterior-alpha audition. Sustained maximum
brightness for approximately 20 seconds sounded harsh; comfort has **not passed**.
This default-selection update does not change timbre parameters, alpha calibration
or any other mapping. Contrast approval does not imply comfort approval.

For an informal design check, let someone else randomize short sound pairs at
amounts 0.25/0.5 and 0.5/0.75, without showing the values. Ask which is brighter
and separately rate comfort. A provisional target such as 8/10 correct for each
pair type is a design checkpoint, not a statistical significance claim. Next,
check whether participants hear the same direction of change in real recordings.
The ability to distinguish isolated sounds does not establish physiological
association, ownership, or reflection during debate.

From `D:\sdd-sonification`, run:

```powershell
& "C:\Users\cc_10\anaconda3\python.exe" -m src.sdd.mapping_audition
```

Default input: raw recomputation of the operator-confirmed human resting recording `obci_eeg1_20260919_194100`, original sample seconds 60–84. Default candidate: sound colour. No electrodes are needed for replay. No new raw samples or audio recording are saved by the interactive player.

| Key | Candidate | What changes | What stays fixed |
| --- | --- | --- | --- |
| 1 | Level | Overall gain -12 to 0 dB | Notes, harmonic spectrum, continuous articulation, effects |
| 2 | Melody | Upper line Eb4 → F4 → G4 over an Abmaj7 bed | Four bed notes, sound colour, articulation, effects |
| 3 | Brightness | Higher harmonic groups gradually become more prominent | Notes, sound-colour template, articulation, effects |
| 4 | Sound colour | Rounded wood → hollow reed → glass organ, interpolated | Notes, overall energy, continuous articulation, fixed effects |
| 5 | Harmony | Abmaj7 → Cmaj7(#11)/G → Dbmaj9 → Bb13sus4 | Note weights, sound colour, continuous articulation, effects |

The colour labels describe spectral palettes within the existing harmonic voice, not recorded acoustic instruments. Brightness controls the balance between harmonic groups; colour changes the harmonic pattern within those groups. A reed palette strongly suppresses even harmonics; the glass palette favours harmonics 2, 6 and 12. All use the same continuing participant-A Synth.

Terminology correction: the earlier mapping-table label `timbre` referred to
the **relative weights of notes inside a chord**, not the timbre of one note.
That note-weight experiment is retired and remains distinct from both the
current brightness control and the already-existing sound-colour candidate.

R restarts the same raw fragment and processing state. Space pauses/resumes. Q or Ctrl+C stops and releases the receiver. Candidate keys switch and repeat the same fragment. The player prints exact note frequencies, weights, applied voicing times and the current mapped parameter. There is a keyboard trigger, no graphical button.

V enables/disables **reimagination**. I creates one external event; E ends it and D declines it. `--reimagination-source peer_B` attributes the explicit button event to debater B, targeting A. Reimagination means a request to reconsider the metric used to weigh arguments; it does not score argument quality or report successful reflection. It moves the current upper voices by up to two semitones and returns, while physiological colour/brightness/level continue. Melody and harmony are refused while reimagination owns the upper voices. A voice for B is not implemented.

```powershell
python -m src.sdd.mapping_audition --mode manual --candidate harmony
python -m src.sdd.mapping_audition --candidate colour --reimagination --reimagination-source peer_B
python -m src.sdd.mapping_audition --render-all
```

## Posterior alpha → brightness check

The existing F3-energy default remains available.  For the approved P3/P4
alpha check, `posterior_alpha` is a distinct input: the mean of the absolute
8–13 Hz Welch power of P3 and P4, measured in uV². Both posterior channels
must pass the existing finite/flatline/saturation checks. It has its own 5th–95th
percentile calibration range after the existing 30 s settling period and 20 s
calibration; it does not use F3's range or the old six-channel relative-band
summary. A degenerate range or invalid window produces no valid control value.

Start the real, explicitly recorded three-round check only after OpenBCI GUI is
LIVE, Raw/uV, and LSL is streaming:

```powershell
& "C:\Users\cc_10\anaconda3\python.exe" -m src.sdd.mapping_audition --mode live --stream-name obci_eeg1 --confirm-live-hardware --input posterior_alpha --candidate brightness --alpha-check-output reports/sdd_v1/live_sessions/alpha_open_closed_YYYYMMDD
```

After a valid calibrated alpha window appears, follow the printed six prompts:
eyes open for 20 seconds, eyes closed for 20 seconds, repeated three times.
The opt-in output contains the verbatim eight-channel raw chunks, task markers,
P3/P4 alpha powers and qualities, amount, and the brightness group parameters.
Markers label the requested condition only; they never trigger sound. The 2 s
causal analysis window, 4 Hz updates, and 0.5 s alpha smoothing are recorded
as processing support/timing, not described as EOG/EMG removal.

Replay can test the same calculation and brightness transport without making a
claim about open/closed eyes:

```powershell
& "C:\Users\cc_10\anaconda3\python.exe" -m src.sdd.mapping_audition --mode replay --input posterior_alpha --candidate brightness --once
```

Manual uses the same low→middle→high→low trajectory; +/- sets a manual amount and T restores the trajectory. Replay and manual are distinct source labels. Live remains opt-in through `--mode live --stream-name obci_eeg1 --confirm-live-hardware`; the new palettes/progression still need live behavioral validation.

## How to hear loudness versus brightness

Loudness means the overall perceived level. Brightness means the relative prominence of higher harmonics: rounded/dark to sharp/clear. Listen to manual_level first: the chord should fade without moving its notes or changing the harmonic balance. Then hear manual_brightness at a comfortable, similar playback level: seek a change in edge/colour while overall measured energy stays close. Human hearing becomes less sensitive to bass and treble at low levels, so a quieter sound can also seem darker; perceived brightness and loudness cannot be perfectly separated by a meter.

In the previous menu, option 2 kept G2 and D3 while replacing A3 with B3 or C#4. These are G5(add9, no third), open G major, and G5(#11, no third). During the 1.35-second crossfade both upper notes can briefly coexist, explaining the impression that B was added and then disappeared. The new melody candidate keeps a complete Abmaj7 bed and moves a separate upper slot.

## Actual pitch material

| Chord | MIDI slots | Notes | Frequencies Hz, approximately |
| --- | --- | --- | --- |
| Abmaj7 | 44,51,55,60,63 | Ab2 Eb3 G3 C4 Eb4 | 103.826,155.563,195.998,261.626,311.127 |
| Cmaj7(#11)/G | 43,48,52,59,66 | G2 C3 E3 B3 F#4 | 97.999,130.813,164.814,246.942,369.994 |
| Dbmaj9 | 49,53,56,60,63 | Db3 F3 Ab3 C4 Eb4 | 138.591,174.614,207.652,261.626,311.127 |
| Bb13sus4 | 46,51,56,60,67 | Bb2 Eb3 Ab3 C4 G4 | 116.541,155.563,207.652,261.626,391.995 |

All five slots use weights 0.26,0.16,0.18,0.22,0.18; the sixth is inactive. Frequencies remain within the established 40–500 Hz interface. Discrete state changes retain hysteresis and at least 1.5 s hold; bank crossfade stays 1.35 s. Mapping smoothing increased from 0.35 to 0.9 s. There is no autonomous rhythm or added randomness. Old options 4/5/7 and 8 were removed from the active menu following listening feedback.

New audio: `reports/sdd_v1/mapping_audition/20261007/`, five manual + five real replay + three source comparisons. The old 19-WAV delivery and the selected G Lydian reference remain intact. The new sound changes are **awaiting human audition**, even after technical checks pass. Please report whether colour really sounds like a different sonic identity, whether harmony differs clearly from melody, source recognition for reimagination, and comfort/fatigue.
