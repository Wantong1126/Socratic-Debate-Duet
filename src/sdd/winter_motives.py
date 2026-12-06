"""Winter trigger clocks. MotiveTransport reads archived twelve-tick scores."""
from collections import deque
from functools import lru_cache
import math

from .music_mapping import hz


@lru_cache(maxsize=128)
def _pool(chord, region, limits):
    # Fold the sounding pitch classes into the register of this playing style.
    lo, hi = [(65, 84), (74, 90), (45, 62), (62, 81), (76, 90), (51, 85)][region]
    classes = {n % 12 for n in chord}
    notes = [n for n in range(128) if n % 12 in classes
             and limits[0] <= hz(n) <= min(limits[1], 1400)]
    return [n for n in notes if lo <= n <= hi] or notes


class MorphingArp:
    """Host-side trigger clock for OSC, note logging and deterministic raw replay."""

    def __init__(self, settings, chords, initial_region, seed, limits):
        self.rate = settings['bpm']/60
        self.seconds = settings['morph_seconds']
        self.chords = chords
        self.chord = None
        self.limits = tuple(limits)
        self.seed = 1 + seed % 2147483646
        self.phases = [[self._draw()*math.tau for _ in range(4)] for _ in range(6)]
        self.region = initial_region
        self.start_weights = [float(i == initial_region) for i in range(6)]
        self.changed_at = 0.
        self.at = None
        self.beats = 0.
        self.next_beat = [0.]*6
        self.steps = [0]*6
        self.origins = [None]*6
        self.requests = deque()

    def request(self, region, at):
        self.requests.append((at, region))

    def _draw(self):
        # Same Park-Miller sequence as the standalone SuperCollider trigger clock.
        self.seed = self.seed*16807 % 2147483647
        return self.seed/2147483647

    def weights(self, at):
        t = min(1., max(0., (at-self.changed_at)/self.seconds))
        mix = t*t*(3-2*t)
        return [w + (float(i == self.region)-w)*mix for i, w in enumerate(self.start_weights)]

    def _drift(self, region, axis, at):
        phase = self.phases[region][axis]
        position = at*(.047 + .013*axis + .003*region) + phase
        index = math.floor(position)
        t = position-index
        mix = t*t*(3-2*t)

        def knot(i):
            x = math.sin((i+1)*127.1 + phase*93.7)*43758.5453
            return 2*(x-math.floor(x))-1

        return (1-mix)*knot(index) + mix*knot(index+1)

    def advance(self, at, rate):
        elapsed = 0 if self.at is None else at-self.at
        if elapsed < 0:
            raise ValueError('arp clock must be monotonic')
        previous, mean_rate = self.beats, (self.rate+rate)*.5
        self.beats += elapsed*mean_rate
        self.at, self.rate = at, rate
        bar = math.floor((self.beats+1e-9)/4)
        if self.region is None or previous == 0 or bar > math.floor((previous+1e-9)/4):
            boundary = at if self.region is None else at-(self.beats-4*bar)/mean_rate
            target = self.region
            while self.requests and self.requests[0][0] <= boundary+1e-8:
                _, target = self.requests.popleft()
            if target != self.region:
                first = self.region is None or not any(self.steps)
                self.start_weights = [float(i == target) for i in range(6)] if first else self.weights(boundary)
                self.region, self.changed_at = target, boundary
        if self.region is None:
            return None

        weights = self.weights(at)
        candidates = []
        for lane, weight in enumerate(weights):
            if self.beats+1e-9 < self.next_beat[lane]:
                continue
            step = self.steps[lane]
            self.steps[lane] += 1
            period = (.25, .5, .25, (2 if step%2 == 0 else 1)/3, .25, 6.)[lane]
            period *= 1 + .026*self._drift(lane, 0, at)
            # Preserve phase through ordinary poll jitter. Drop missed notes after a stall.
            self.next_beat[lane] += period
            if self.next_beat[lane] <= self.beats:
                self.next_beat[lane] = self.beats+period
            density = (1., .40, 1., 1., .42, 1.)[lane]
            if weight > 0 and (step == 0 or self._draw() < weight*density):
                candidates.append((lane, step, period))
        if not candidates:
            return None
        # At most one attack per host tick, including coincident clocks in a morph.
        ticket = self._draw()*sum(weights[c[0]] for c in candidates)
        for lane, step, period in candidates:
            ticket -= weights[lane]
            if ticket <= 0:
                break
        return self._note(lane, step, period/rate, at, weights[lane])

    def _note(self, lane, step, interval, at, weight):
        chord = tuple(self.chord or self.chords[lane])
        pool = _pool(chord, lane, self.limits)
        if not pool:
            return None
        span = (self._drift(lane, 1, at)+1)*.5
        size = max(1, int(len(pool)*(.72+.28*span)+.5))
        origin = self.origins[lane]
        if lane == 0:
            degree = next((i for i in range(size) if origin is None or pool[i] > origin), 0)
        elif lane == 2:
            degree = 0 if step%4 != 3 else (1+step//4) % size
        elif lane == 3:
            degree = (step//2 + (1+int(2*span))*(step%2)) % size
        elif lane == 5:
            degree = size-1 if origin is None or origin < (pool[0]+pool[size-1])*.5 else 0
        else:
            degree = int(self._draw()*size)
        pitch = pool[degree]
        self.origins[lane] = pitch
        pan = (-.24, .35, -.08, .3*(-1)**step, .76, .30*(-1)**step)[lane]
        if lane == 4 and self._draw() < .5:
            pan = -pan
        pan += .16*self._drift(lane, 2, at)
        hold = interval*(.74, .14, .48, .86, .18, .95)[lane]*(1+.12*self._drift(lane, 3, at))
        accent = 1 if step%4 == 0 else (.80, .76, .65, .80, .77, .85)[lane]
        return dict(region=lane, pitch=pitch, origin=origin if origin in pool else pool[0],
                    chord=chord, pan=pan, interval=interval, hold=hold,
                    strength=accent*math.sqrt(weight))


def validate_score(score, chords):
    regions = score['regions']
    if not 30 <= score['bpm'] <= 180 or [r['channel'] for r in regions] != [
            'F3', 'F4', 'C3', 'C4', 'P3', 'P4']:
        raise ValueError('regional score needs a tempo and six ordered EEG channels')
    for row, chord in zip(regions, chords):
        ticks, notes = row['ticks'], row['notes']
        if (not ticks or ticks[0] != 0 or ticks != sorted(set(ticks))
                or any(type(t) is not int or not 0 <= t < 48 for t in ticks)):
            raise ValueError('regional onsets must be ordered ticks in a four-beat bar')
        if (not row['degrees'] or any(type(i) is not int or not 0 <= i < len(notes) for i in row['degrees'])
                or not {n % 12 for n in notes} <= {n % 12 for n in chord}):
            raise ValueError('regional pitches must come from the corresponding chord')
        if (not 0 < row['hold'] <= 1 or not row['pan'] or not row['strength']
                or any(not -1 <= p <= 1 for p in row['pan'])
                or any(not 0 < a <= 1 for a in row['strength'])):
            raise ValueError('invalid regional articulation')


class MotiveTransport:
    def __init__(self, score, initial_region):
        self.score = score
        self.at = None
        self.phase = 0.
        self.tick = -1
        self.region = initial_region
        self.requests = deque()
        self.first_bar = 0
        self.rate = score['bpm'] / 60

    def request(self, region, at):
        self.requests.append((at, region))

    def advance(self, at, rate):
        mean_rate = (self.rate + rate) / 2
        if self.at is not None:
            if at < self.at:
                raise ValueError('regional clock must be monotonic')
            self.phase += (at - self.at) * 12 * mean_rate
        self.at, self.rate = at, rate
        previous, self.tick = self.tick, math.floor(self.phase + 1e-8)
        if self.tick == previous:
            return None
        bar, position = divmod(self.tick, 48)
        if bar != previous // 48:
            boundary = at - (self.phase - bar*48) / (12 * mean_rate)
            request = self.region
            while self.requests and self.requests[0][0] <= boundary + 1e-8:
                _, request = self.requests.popleft()
            if request != self.region:
                self.region, self.first_bar = request, bar
        if self.region is None:
            return None
        row = self.score['regions'][self.region]
        # Small host jitter may cross an onset. After a stall skip the backlog.
        earliest = max(0, previous + 1 - bar * 48) if self.tick - previous <= 4 else position
        hits = [i for i, tick in enumerate(row['ticks']) if earliest <= tick <= position]
        if not hits:
            return None
        index = hits[-1]
        number = (bar - self.first_bar) * len(row['ticks']) + index
        def cycle(key, offset=0):
            values = row[key]
            return values[(number + offset) % len(values)]
        next_tick = (row['ticks'] + [48])[index + 1]
        interval = (next_tick - row['ticks'][index]) / (12 * rate)
        pitch = row['notes'][cycle('degrees')]
        # P4 launches its first arc from the low end of its own chord.
        origin = row['notes'][cycle('degrees', -1)] if number else row['notes'][0]
        return dict(region=self.region, pitch=pitch, origin=origin, pan=cycle('pan'),
                    strength=cycle('strength'), interval=interval, hold=interval*row['hold'])
