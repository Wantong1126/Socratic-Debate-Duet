"""Single-participant pre-performance replay through the shared Winter pad."""
from dataclasses import asdict
import math
from pathlib import Path

from .alpha_brightness import AlphaDetector, AlphaSettings, PosteriorAlpha, calibrate_alpha
from .association_check import digest, recording_markers
from .audition_features import EnergyProcessor
from .music_mapping import MusicMapping
from .performance import PerformanceEngine
from .replay_source import RawSampleReplay


PREROLL_SECONDS = .05


def calibration_spans(source, markers):
    spans = {}
    for condition in ('eyes_open', 'eyes_closed'):
        phase = f'validation_{condition}_round1'
        bounds = []
        for action in ('start', 'end'):
            matches = [mark for mark in markers if mark['check'] == 'alpha'
                       and mark['phase'] == phase and mark['action'] == action]
            if len(matches) != 1:
                raise ValueError('alpha association requires one marked first open/closed pair from this recording')
            mark = matches[0]
            if 'sample_index' in mark:
                index = mark['sample_index']
                if not isinstance(index, int) or not 0 <= index <= len(source.relative):
                    raise ValueError('alpha calibration marker has an invalid sample index')
                at = float(source.relative[min(index, len(source.relative)-1)])
            else:
                at = float(mark['sample_t'])
            bounds.append(at)
        spans[condition] = tuple(bounds)
    open_start, open_end = spans['eyes_open']
    closed_start, closed_end = spans['eyes_closed']
    if not 0 <= open_start < open_end <= closed_start < closed_end <= source.relative[-1]:
        raise ValueError('alpha calibration labels must have ordered, non-overlapping sample ranges')
    return spans


def sustained_score(config, targets, start, end):
    engine = PerformanceEngine(config)
    score = [engine.start_voice('A', .01, alpha_association=True)] + engine.emit_voicing('A', .03)
    previous = None
    initial = config['brightness_normal']
    for at, weights in targets:
        if at > start:
            break
        initial = weights
    for at, weights in [(start, initial), *[(at, weights) for at, weights in targets if start < at < end]]:
        if previous != weights:
            score.extend(engine.spectrum_target('A', weights, PREROLL_SECONDS+at-start))
            previous = weights
    off_at = PREROLL_SECONDS+end-start
    score.extend([[off_at, ['n_set', engine.node('A'), 'gate', 0]], [off_at+24., ['c_set', 0, 0]]])
    return score


def association_replay(directory, config, start=None, duration=None, legacy_config=None):
    directory = Path(directory)
    source = RawSampleReplay(directory, tolerate_invalid_timestamps=True)
    markers = recording_markers(directory, source)
    spans = calibration_spans(source, markers)
    calibration_end = spans['eyes_closed'][1]
    start = calibration_end if start is None else start
    source_end = float(source.relative[-1])
    if not math.isfinite(start) or not calibration_end <= start < source_end:
        raise ValueError(f'alpha association --start must be after first-pair calibration ({calibration_end:.3f}s) and within raw replay')
    if duration is not None and (not math.isfinite(duration) or duration <= 0):
        raise ValueError('alpha association --duration must be finite and positive')
    end = source_end if duration is None else min(source_end, start+duration)

    settings = AlphaSettings(**config.get('alpha_association', {}))
    feature = PosteriorAlpha(source.metadata['config']['analysis'], source.sample_rate, settings)
    legacy = EnergyProcessor(source.metadata['config'], source.sample_rate, 'posterior_alpha') if legacy_config else None
    raw_times = source.original_lsl-source.sample_clock_origin
    observations = []
    index = 0
    for row in source.rows:
        if row['kind'] != 'raw':
            continue
        data = row['data']
        next_index = index+len(data['samples'])
        chunk = slice(index, next_index)
        accepted = data.get('acquisition_quality', {}).get('accepted', True)
        observations.extend(feature.add(source.samples[chunk], raw_times[chunk], accepted=accepted))
        if legacy is not None:
            if accepted and all(math.isfinite(stamp) for stamp in raw_times[chunk]):
                legacy.add(source.samples[chunk], source.relative[chunk])
            else:
                legacy.reset()
        index = next_index
        if source.relative[index-1] >= end:
            break

    thresholds, evidence = calibrate_alpha(observations, spans, settings)
    detector = AlphaDetector(thresholds, settings.confirmation_seconds)
    targets, trace, transitions = [], [], []
    for obs in observations:
        if not calibration_end <= obs.sampled_at < end:
            continue
        evidence_at = detector.update(obs)
        quality = 'unknown' if obs.power_uv2 is None else 'valid'
        trace.append(dict(asdict(obs), quality=quality, last_confirmed_state=detector.state))
        if evidence_at is not None:
            endpoint = 'bright' if detector.state == 'enhanced' else 'normal'
            targets.append((obs.sampled_at, config['brightness_'+endpoint]))
            transitions.append(dict(state=detector.state, evidence_raw_seconds=evidence_at,
                confirmed_raw_seconds=obs.sampled_at,
                confirmation_elapsed_seconds=obs.sampled_at-evidence_at,
                audio_score_seconds=PREROLL_SECONDS+obs.sampled_at-start if obs.sampled_at >= start else None))

    scores = {'after': sustained_score(config, targets, start, end)}
    if legacy is not None:
        mapping = MusicMapping('brightness', dict(legacy_config, groups_low=config['brightness_normal'],
                                                   groups_high=config['brightness_bright']))
        before = []
        for row in legacy.rows:
            if row['valid'] and row['t'] < end:
                controls = mapping.update(row['amount'], row['t'])['controls']
                before.append((row['t'], [controls[f'musicGroup{group}'] for group in range(1, 5)]))
        if not before or before[0][0] >= end:
            raise ValueError('before comparison has no valid legacy posterior-alpha calibration in this replay')
        scores = dict(before=sustained_score(config, before, start, end), **scores)

    report = dict(source='marked participant A raw replay; fixed A chord; no live calibration or blink events',
        stage='pre-performance', recording=str(directory), records_sha256=digest(directory/'records.jsonl'),
        calibration=dict(first_pair=evidence, thresholds_uv2=asdict(thresholds),
            marker_clock='legacy estimated' if any('legacy_marker_time' in mark for mark in markers) else 'saved sample index/time'),
        replay_raw_seconds=[start, end], audio_preroll_seconds=PREROLL_SECONDS,
        analysis=dict(asdict(settings), band_hz=feature.band_hz, nominal_sample_rate_hz=source.sample_rate,
            window_samples=feature.window_samples, hop_samples=feature.hop_samples,
            nominal_feature_rate_hz=source.sample_rate/feature.hop_samples),
        comparison='legacy continuous feature/shaping on identical Winter pad and endpoints' if legacy else None,
        transitions=transitions, observations=trace,
        latency_scope='sample-clock feature/evidence and scheduled OSC score times; no wall-clock/audio-loopback measurement')
    return scores, report
