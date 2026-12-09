# Jaw muscle activity – speed

本文记录撤回 2026 年 12 月 8 日最后一轮修改后的实际实现。咬肌强度经过个人校准后成为连续的 0–1 数值。A 用它控制选和弦的机会频率，B 用它控制旋律的基础拍速。

## Signal and personal calibration

For each participant \(p\), let \(x_p[k]\) be the CH8 jaw EMG signal in microvolts after causal 20–90 Hz filtering and a 50 Hz notch filter. The activity descriptor is the root-mean-square amplitude over the latest 0.25-second window, updated at approximately 20 Hz.

\[
R_p(t)=\sqrt{\frac{1}{N}\sum_{k\in W_t}x_p[k]^2},
\qquad N=\operatorname{round}(0.25f_s).
\]

Personal calibration defines two anchors from valid relaxed and light-bite windows.

\[
L_p=\operatorname{percentile}_{50}(R_p^{\mathrm{relaxed}}),
\qquad
U_p=\operatorname{percentile}_{90}(R_p^{\mathrm{light\ bite}}).
\]

The continuous activity target is

\[
j_p(t)=\operatorname{clip}_{[0,1]}
\left(\frac{R_p(t)-L_p}{U_p-L_p}\right).
\]

Here, 0 represents the participant's relaxed anchor and 1 the calibrated light-bite anchor. Intermediate amplitudes produce intermediate activity targets. RMS is already an amplitude measure, so the normalization uses \(R_p\) directly.

The processor smooths this target before passing it to the music scheduler.

\[
J_p[n]=J_p[n-1]
 +\left(1-e^{-\Delta t/\tau_J}\right)
 \left(j_p[n]-J_p[n-1]\right),
\qquad \tau_J=0.25\ \mathrm{s}.
\]

The first valid observation initializes the smoothed activity. Calibration requires at least two seconds of valid relaxed and active descriptor windows, a range of at least 1 µV, and \(U_p\geq2L_p\).

## Continuous speed targets

A controls the frequency of opportunities to select a chord.

\[
f_A^*(t)=0.125+0.375J_A(t)
\quad\text{selection opportunities per second}.
\]

B controls the underlying beat rate of its playing pattern.

\[
f_B^*(t)=1.2+0.3J_B(t)
\quad\text{beats per second},
\]

\[
\operatorname{BPM}_B^*(t)=72+18J_B(t).
\]

| Smoothed activity \(J\) | A selection interval at steady speed | B underlying tempo |
| --- | --- | --- |
| 0 | 8 s | 72 BPM |
| 0.5 | 3.2 s | 81 BPM |
| 1 | 2 s | 90 BPM |

The music scheduler applies a second smoothing stage to each speed target. For a target held over an update interval,

\[
f_p(t+\Delta t)=f_p^*
 +\left(f_p(t)-f_p^*\right)e^{-\Delta t/\tau_f},
\qquad \tau_f=0.25\ \mathrm{s}.
\]

The A selection clock preserves its accumulated phase while speed changes. Its integrated phase increment is

\[
\Delta\phi_p=f_p^*\Delta t
 +(f_p(t)-f_p^*)\tau_f
 \left(1-e^{-\Delta t/\tau_f}\right).
\]

For A, crossing a whole phase creates a selection opportunity. Selecting the currently sounding chord continues the held chord.

B uses the smoothed speed from `RateClock.tick()` and accumulates beats in `MorphingArp.advance()` by trapezoidal integration between successive updates.

\[
\Delta\phi_B=\frac{f_B[n-1]+f_B[n]}{2}\Delta t.
\]

The beat clock feeds the selected pattern, whose subdivisions, rests and morph determine actual note onsets. For example, F3 takes approximately a quarter beat per step and C3 a half beat per step, with small timing variation.

## Association and performance behavior

- Each participant controls their own speed. Jaw activity is independent of the EEG scores used to choose A's chord or B's playing pattern.
- B's target-pattern selection is sampled every five seconds. Jaw activity changes the beat rate used to play the pattern.
- Invalid jaw input holds the last valid speed during performance. The separate EEG quality rules can hold or mute a part.
- During A's blink gesture, A's latest speed state is queued for handoff. B continues independently.
- The restored implementation uses jaw activity for these musical clocks. Its internal A timbre drift has its own synthesis rates.
- The restored manual speed audition supplies three input segments, relaxed for 0–8 seconds, active for 8–16 seconds, then relaxed for 16–24 seconds. This stimulus produces large endpoint changes even though the mapping and clocks support intermediate values.

## Implementation functions

| Stage | Function or configuration |
| --- | --- |
| Filtering, RMS window and activity normalization | `BodyProcessor.reset()` and `BodyProcessor.add_sample()` in [association_features.py](../src/sdd/association_features.py) |
| Personal anchors and calibration checks | `BodyProcessor.freeze()` in [association_features.py](../src/sdd/association_features.py) |
| Signal-quality handling and delivery of the activity value | `DuetSignals.status()` in [duet_signals.py](../src/sdd/duet_signals.py) |
| Passing each participant's activity into music | `DuetPerformance._advance_music()` in [duet_performance.py](../src/sdd/duet_performance.py) |
| Continuous target-speed calculation | `speed_bounds()` and `PerformanceScheduler.advance()` in [performance.py](../src/sdd/performance.py) |
| Speed smoothing and phase integration | `RateClock.tick()` in [performance.py](../src/sdd/performance.py) |
| B pattern subdivisions and actual note scheduling | `MorphingArp.advance()` in [winter_motives.py](../src/sdd/winter_motives.py) |
| Signal-processing and calibration parameters | `jaw` section in [association_check.json](../config/association_check.json) |
| A speed bounds, speed smoothing, B base tempo and jaw floor ratio | `speed` and `motive_arp` sections in [winter_sound.json](../config/winter_sound.json) |

These formulas describe the shared Winter version-2 mapping used by the restored current configuration. Historical recordings can contain earlier speed settings and enter their saved replay path.
