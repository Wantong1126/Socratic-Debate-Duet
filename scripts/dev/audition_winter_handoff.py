"""Rehearse alternate Winter mappings against the raw take used for listening file 05."""
import argparse
import copy
import json
import math
import re
import struct
import subprocess
import tempfile
from collections import Counter
from itertools import groupby
from pathlib import Path

import imageio_ffmpeg
import numpy as np
from pythonosc.osc_message_builder import OscMessageBuilder
from scipy.io import wavfile

from src.sdd.duet_performance import DuetPerformance
from src.sdd.performance import PerformanceEngine, ROOT
from src.sdd.winter_motives import MorphingArp


PALETTE = [
    [41, 48, 57, 64, 67], [40, 47, 55, 62, 69], [38, 45, 53, 60, 64],
    [43, 50, 57, 60, 67], [48, 55, 62, 64, 71], [45, 52, 55, 60, 74],
]
PALETTE_NAMES = ['Fmaj9', 'Em7(add11)', 'Dm9', 'Gsus4(add9)', 'Cmaj9', 'Am7(add11)']
RATE = 48000
WINDOW = (83, 93)  # Seconds in the archived score including its 50 ms preroll.


class OnePattern(MorphingArp):
    def weights(self, at):
        return [float(i == self.region) for i in range(6)]


class AuditionEngine(PerformanceEngine):
    def select_group(self, role, *, energy, valid, at):
        if role == 'A':
            return super().select_group(role, energy=energy, valid=valid, at=at)
        eligible = [i for i, ok in enumerate(valid) if ok]
        high = max((energy[i] for i in eligible), default=None)
        tied = [i for i in eligible if energy[i] == high]
        previous = self.states['B'].group
        if previous in tied:
            target = previous
        elif tied and (len(tied) == 1 or previous is not None):
            target = tied[0]
        else:
            target = None
        messages = [] if target is None else self.set_group('B', target, at)
        return messages, dict(t=at, participant_id=role, top=tied, selected=target)

    def write_voicing(self, role, notes, at, *, drift_focus=None, drift_lowest=False):
        if role == 'A' and drift_focus is not None:
            notes = [min(notes), *self.last_a_chord[1][1:]]
        return super().write_voicing(role, notes, at, drift_focus=drift_focus, drift_lowest=drift_lowest)


class SharedBarEngine(AuditionEngine):
    """Audition committing pending A requests before B reads its chord on a downbeat."""

    def __init__(self, music, *, selection_seed):
        super().__init__(music, selection_seed=selection_seed)
        self.pending_chords = []
        self.commits = []

    def set_group(self, role, group, at):
        if role != 'A' or self.last_a_chord is None:
            return super().set_group(role, group, at)
        self.pending_chords.append((at, group))
        return []

    def play_motive(self, at, rate):
        clock = self.motives
        messages = []
        if self.pending_chords and not self.drift and clock.at is not None:
            # Match MorphingArp.advance's trapezoidal beat integration and boundary epsilon.
            mean_rate = (clock.rate + rate) * .5
            next_beat = clock.beats + (at-clock.at)*mean_rate
            bar = math.floor((next_beat+1e-9)/4)
            if bar > math.floor((clock.beats+1e-9)/4):
                boundary = at-(next_beat-4*bar)/mean_rate
                due = [req for req in self.pending_chords if req[0] <= boundary+1e-8]
                if due:
                    requested, group = due[-1]
                    self.pending_chords = self.pending_chords[len(due):]
                    if group != self.states['A'].group:
                        self.commits.append((requested, at, group))
                        messages.extend(super().set_group('A', group, at))
        return messages + super().play_motive(at, rate)


class ScoreRecorder:
    def __init__(self):
        self.start = None
        self.messages = []
        self.notes = Counter()

    def write(self, kind, at, data):
        if kind == 'stage' and data['stage'] == 'performance':
            self.start = at
        if self.start is None:
            return
        if kind == 'music':
            self.messages.extend((t - self.start + .05, cmd) for t, cmd in data)
        if kind == 'b_note' and WINDOW[0] <= at - self.start + .05 < WINDOW[1]:
            self.notes[data['group']] += 1


def remap(take, snapshot, alternative, *, shared_bar=False, full=False):
    music = copy.deepcopy(snapshot['music_config'])
    if alternative:
        music.update(groups_A=PALETTE, groups_B=PALETTE, group_names_A=PALETTE_NAMES)
    recorder = ScoreRecorder()
    seed = snapshot['seed']
    duet = DuetPerformance(snapshot['config'], music, seed, recorder, sound=lambda *_: None,
                           prompt=lambda *args, **kwargs: None)
    engine_type = SharedBarEngine if shared_bar else AuditionEngine
    engine = engine_type(music, selection_seed=seed)
    arp = music['motive_arp']
    engine.motives = OnePattern(arp, music['groups_A'], None, arp['seed'], music['frequency_range_hz'])
    duet.engine = duet.music_scheduler.engine = engine
    actions = duet.replay_actions()
    with (take/'records.jsonl').open(encoding='utf-8') as stream:
        for line in stream:
            row = json.loads(line)
            if not full and recorder.start is not None and row['t'] - recorder.start >= WINDOW[1]+1:
                break
            if row['kind'] in actions:
                actions[row['kind']](row['t'], row['data'])
    if recorder.start is None or duet.at-recorder.start < WINDOW[1] or (full and not duet.stopped):
        raise ValueError('take did not reach the requested end')
    print('B attacks in listening window (0=F3 .. 5=P4):', recorder.notes, flush=True)
    if shared_bar:
        delays = [commit-request for request, commit, _ in engine.commits]
        print('A chord changes:', len(delays), 'wait seconds (median, p95, max):',
              np.round(np.percentile(delays, [50, 95, 100]), 3), flush=True)
        for requested, committed, group in engine.commits:
            relative = committed-recorder.start+.05-WINDOW[0]
            if 0 <= relative < WINDOW[1]-WINDOW[0]:
                print(f'A group {group+1}: clip {relative:.3f}s, waited {committed-requested:.3f}s', flush=True)
    return sorted(recorder.messages, key=lambda pair: pair[0])


def packet(t, commands):
    data = b'#bundle\0' + struct.pack('>Q', round(t * 2**32))
    for command in commands:
        builder = OscMessageBuilder(address='/'+command[0])
        for value in command[1:]:
            builder.add_arg(value)
        message = builder.build().dgram
        data += struct.pack('>I', len(message)) + message
    return struct.pack('>I', len(data)) + data


def render(sc, folder, snapshot_dir, name, score, roles, window=WINDOW):
    ids = [1000+i for i, role in enumerate('AB') if role in roles]
    sample_dir = ROOT/'sound/samples/bowed_vibraphone'
    bank = json.loads((sample_dir/'manifest.json').read_text(encoding='utf-8'))['samples']
    osc = folder/(name+'.osc')
    end = window[1]+1
    with osc.open('wb') as out:
        out.write(packet(0, [['g_new', 1, 0, 0]]))
        for definition in ('winterGround', 'winterBowedArp'):
            out.write(packet(0, [['d_load', str(snapshot_dir/(definition+'.scsyndef'))]]))
        for i, sample in enumerate(bank):
            out.write(packet(0, [['b_allocRead', i, str(sample_dir/sample['file']), 0, -1]]))
        for t, rows in groupby(score, key=lambda row: row[0]):
            if t >= end:
                break
            commands = [c for _, c in rows if c[2 if c[0]=='s_new' else 1] in ids]
            if commands:
                out.write(packet(t, commands))
        out.write(packet(end, [['n_free', *ids]]))
        out.write(packet(end+1, [['c_set', 0, 0]]))
    wav = folder/(name+'.wav')
    process = subprocess.run([sc, '-o','2','-i','0','-m','262144','-w','1024','-V','-1',
                              '-N',str(osc),'_',str(wav),str(RATE),'WAV','float'], capture_output=True)
    log = (process.stdout+process.stderr).decode(errors='replace')
    if process.returncode or re.search('FAILURE|exception|not found|ERROR', log, re.I):
        raise RuntimeError(f'{name}: server exit {process.returncode} {log[-2000:]}')
    sr, x = wavfile.read(wav)
    first, last = (round(t*sr) for t in window)
    clip = x[first:last].copy()
    if sr != RATE or clip.shape != (last-first,2) or not np.isfinite(clip).all() or np.max(abs(clip)) < .001:
        raise ValueError(f'invalid capture: {name}')
    return clip


def loudness(ff, x):
    args = [ff, '-hide_banner','-f','f32le','-ar',str(RATE),'-ac','2','-i','pipe:0',
            '-af','ebur128=peak=true','-f','null','-']
    result = subprocess.run(args, input=x.astype('<f4').tobytes(), capture_output=True, check=True)
    return float(re.findall(r'I:\s*(-?[\d.]+) LUFS', result.stderr.decode(errors='replace'))[-1])


def comparison(output, clips):
    ff = imageio_ffmpeg.get_ffmpeg_exe()
    audio = []
    for clip in clips:
        z = clip * 10**((-22-loudness(ff, clip))/20)
        ramp = np.linspace(0, 1, 480)[:,None]
        z[:480] *= ramp
        z[-480:] *= 1-ramp
        if audio:
            audio.append(np.zeros((RATE,2), dtype=np.float32))
        audio.append(z)
    data = np.concatenate(audio).astype('<f4')
    subprocess.run([ff,'-v','error','-y','-f','f32le','-ar',str(RATE),'-ac','2','-i','pipe:0',
                    '-c:a','libmp3lame','-b:a','256k',str(output)], input=data.tobytes(), check=True)
    result = subprocess.run([ff,'-v','error','-i',str(output),'-f','f32le','pipe:1'],
                            capture_output=True, check=True)
    decoded = np.frombuffer(result.stdout, dtype='<f4').reshape(-1,2)
    levels = [loudness(ff, decoded[i*11*RATE:(i*11+10)*RATE]) for i in range(len(clips))]
    if decoded.shape != data.shape or max(abs(value+22) for value in levels) > .5:
        raise ValueError(f'unmatched MP3: {output} {levels}')
    print(output.name, len(decoded)/RATE, 'seconds, LUFS', levels, flush=True)


def full_take(args, snapshot):
    score = remap(args.take, snapshot, True, shared_bar=True, full=True)
    stop = max(t for t, cmd in score if cmd[0]=='n_set' and 'gate' in cmd and cmd[cmd.index('gate')+1]==0)
    ff = imageio_ffmpeg.get_ffmpeg_exe()
    with tempfile.TemporaryDirectory() as temp:
        temp = Path(temp)
        clip = render(args.scsynth, temp, args.snapshot, 'complete', score, 'AB', (.05, stop+12))
        gain = -21.4-loudness(ff, clip)  # Match the released rehearsal MP3.
        wav = temp/'excerpt.wav'
        wavfile.write(wav, RATE, clip)
        out = args.output/'10_full_duet_candidate.mp3'
        subprocess.run([ff,'-v','error','-y','-i',str(wav),'-af',f'volume={gain}dB',
                        '-c:a','libmp3lame','-b:a','256k',str(out)], check=True)
        encoded = subprocess.run([ff,'-v','error','-i',str(out),'-f','f32le','pipe:1'],
                                 capture_output=True, check=True)
        decoded = np.frombuffer(encoded.stdout, dtype='<f4').reshape(-1,2)
        level = loudness(ff, decoded)
        if decoded.shape != clip.shape or abs(level+21.4) > .5 or np.max(abs(decoded)) >= 1.:
            raise ValueError(f'full-take level or duration: {out} {level}')
        lanes = Counter(c[c.index('noteRegion')+1] for _, c in score if 'noteRegion' in c)
        print(out.name, len(decoded)/RATE, 'seconds, LUFS', level, 'B attacks by lane:', lanes, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--take', type=Path, required=True)
    parser.add_argument('--snapshot', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--scsynth', default='C:/Program Files/SuperCollider-3.14.1/scsynth.exe')
    parser.add_argument('--full', action='store_true', help='render the full shared-bar candidate')
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    snapshot = json.loads((args.snapshot/'metadata.json').read_text(encoding='utf-8'))
    if args.full:
        full_take(args, snapshot)
        return
    original = []
    for line in (args.snapshot/'duet.score').read_text(encoding='utf-8').splitlines():
        for t, *commands in json.loads(line):
            original.extend((t, c) for c in commands)
    candidate = remap(args.take, snapshot, False)
    family = remap(args.take, snapshot, True)
    shared = remap(args.take, snapshot, True, shared_bar=True)
    with tempfile.TemporaryDirectory() as temp:
        def take(name, score, roles):
            return render(args.scsynth, Path(temp), args.snapshot, name, score, roles)
        for filename, roles in [('06_A_blink_voicing', 'A'), ('07_B_one_pattern', 'B'),
                                ('08_duet_chord_family', 'AB')]:
            clips = [take(filename+'_base', original, roles), take(filename+'_candidate', candidate, roles)]
            if roles == 'AB':
                clips.append(take(filename+'_family', family, roles))
                clips.append(take(filename+'_shared', shared, roles))
            comparison(args.output/(filename+'.mp3'), clips)


if __name__ == '__main__':
    main()
