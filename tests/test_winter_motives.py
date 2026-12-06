import json
import math
import subprocess
import tempfile
import unittest
from pathlib import Path

from src.sdd.music_mapping import hz
from src.sdd.performance import ROOT, PerformanceEngine, PerformanceScheduler, load_performance_config


class MorphingArpTests(unittest.TestCase):
    def setUp(self):
        self.config = load_performance_config(ROOT/'config/first_live.json')

    def test_six_styles_follow_the_sounding_a_chord_and_drift_while_held(self):
        counts = []
        for region in range(6):
            engine = PerformanceEngine(self.config)
            engine.set_group('A', 1, 0)
            engine.set_group('B', region, 0)
            notes, pitches = [], []
            for tick in range(3600):
                for _, message in engine.advance(tick/100):
                    notes.append(dict(zip(message[2::2], message[3::2])))
                    pitches.append(engine.last_b_note[1])
            with self.subTest(region=region):
                self.assertEqual({n['noteRegion'] for n in notes}, {region})
                self.assertLessEqual(set(p % 12 for p in pitches), {p % 12 for p in self.config['groups_A'][1]})
                self.assertGreater(len(set(pitches)), 1)
                for key in ('notePan', 'noteHold'):
                    self.assertGreater(len({round(n[key], 4) for n in notes}), 3)
                self.assertTrue(all(-1 <= n['notePan'] <= 1 and n['noteHold'] > 0 for n in notes))
                if region == 2:
                    self.assertGreater(pitches.count(min(pitches)), len(pitches)*.7)
                if region == 4:
                    self.assertGreater(max(n['notePan'] for n in notes)-min(n['notePan'] for n in notes), 1.4)
                if region == 5:
                    self.assertTrue(all(n['noteSlot'] >= 8 and n['noteHold'] > 3 for n in notes))
                    self.assertTrue(all(abs(math.log2(n['noteFrequency']/n['glideOrigin'])) > 1 for n in notes))
                counts.append(len(notes))
        self.assertGreater(counts[0], counts[1]*2)
        self.assertGreater(counts[2], counts[3])
        self.assertGreater(counts[4], counts[5]*3)

    def test_interrupted_morph_starts_from_audible_weights_and_keeps_old_onsets(self):
        engine = PerformanceEngine(self.config)
        transport = engine.motives
        lanes = set()
        for i in range(2401):
            at = i/100
            if i == 390:
                engine.set_group('B', 4, at)
            if i == 790:
                engine.set_group('B', 3, at)
            before = transport.weights(at)
            for _, message in engine.advance(at):
                if 6 <= at < 17:
                    lanes.add(engine.last_b_note[2])
            if i == 800:
                self.assertEqual(transport.region, 3)
                self.assertGreater(before[4], 0)
                for a, b in zip(before, transport.weights(at)):
                    self.assertAlmostEqual(a, b)
        self.assertEqual(lanes, {0, 3, 4})
        self.assertAlmostEqual(transport.weights(24)[3], 1.)

    def test_p4_blink_keeps_its_slot_and_chord_when_a_changes(self):
        engine = PerformanceEngine(self.config)
        engine.emit_voicing('A', 0)
        engine.set_group('B', 5, 0)
        engine.set_performance(True, 0)
        engine.advance(0)
        pitch = engine.last_b_note[1]
        engine.set_group('A', 1, .15)
        command = engine.accept_blink('B', dict(event_id=1, valid=True, onset_t=.2, t=.2), .2)[0][1]
        self.assertEqual(command[2:4], ['trembleSlot', 8])
        neighbor = engine.blinks[-1]['midi'][1]
        self.assertLess(neighbor, pitch)
        self.assertIn(neighbor % 12, {n % 12 for n in self.config['groups_A'][0]})

    def test_sc_and_host_generate_the_same_events(self):
        from src.sdd.mapping_audition import find_sclang
        try:
            language = find_sclang()
        except RuntimeError as exc:
            self.skipTest(str(exc))
        # Integer-second bar boundaries give both clients the exact same retarget times.
        self.config['motive_arp']['bpm'] = 60
        engine = PerformanceEngine(self.config)
        engine.emit_voicing('A', 0)
        expected = []
        for i in range(5600):
            region = min(i//800, 5)
            engine.set_group('B', region, i/100)
            for _, msg in engine.advance(i/100):
                expected.append([i, *msg[3::2]])
        path = (ROOT/'sound/winter_arp.scd').as_posix()
        source = f"""(
            var tick;
            "{path}".load;
            tick = ~winterArpClock.(8,16);
            5600.do {{ |i|
                var note = tick.(i/100, 1, i.div(800).min(5), [41,45,48,52,55]);
                if(note.notNil) {{ (["NOTE",i] ++ note[1,3..]).join("|").postln }};
            }};
            0.exit;
        )"""
        with tempfile.TemporaryDirectory() as directory:
            script = Path(directory)/'arp_check.scd'
            script.write_text(source, encoding='utf-8')
            run = subprocess.run([language, '-u', '0', '-D', str(script)], capture_output=True,
                                 timeout=30, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        log = run.stdout.decode(errors='replace')
        self.assertEqual(run.returncode, 0, log[-1000:])
        self.assertNotIn('ERROR:', log)
        actual = [[float(v) for v in line.split('|')[1:]] for line in log.splitlines() if line.startswith('NOTE|')]
        self.assertEqual(len(actual), len(expected))
        for native, host in zip(actual, expected):
            for a, b in zip(native, host, strict=True):
                self.assertAlmostEqual(a, b, places=6)


class ArchivedWinterMotiveTests(unittest.TestCase):
    def setUp(self):
        self.config = load_performance_config(ROOT/'config/first_live.json')
        del self.config['motive_arp']
        self.config['motive_score'] = json.loads((ROOT/'config/winter_motives.json').read_text(encoding='utf-8'))
        self.config['groups_B'] = [row['notes'] for row in self.config['motive_score']['regions']]
        self.tick = 60 / self.config['motive_score']['bpm'] / 12

    def test_two_bars_of_each_region(self):
        rhythms = [range(0, 48, 3), [0, 15, 33, 39], range(0, 48, 3),
                   [0, 8, 12, 20, 24, 32, 36, 44], [0, 6, 9, 21, 27, 30, 42], [0, 30]]
        for region, rhythm in enumerate(rhythms):
            with self.subTest(region=region):
                engine = PerformanceEngine(self.config, selection_seed=8)
                engine.set_group('B', region, 0)
                steps, pitches, pans = [], [], []
                for step in range(96):
                    messages = engine.advance(step*self.tick)
                    if messages:
                        self.assertEqual(len(messages), 1)
                        message = messages[0][1]
                        args = dict(zip(message[2::2], message[3::2]))
                        pitch = engine.last_b_note[1]
                        self.assertEqual((args['motiveRegion'], args['noteFrequency']), (region, hz(pitch)))
                        self.assertIn(pitch % 12, {n % 12 for n in self.config['groups_A'][region]})
                        steps.append(step)
                        pitches.append(pitch)
                        pans.append(args['notePan'])
                self.assertEqual(steps, list(rhythm) + [t+48 for t in rhythm])
                if region == 0:
                    self.assertEqual(pitches, [65,69,72,76,79]*6 + [65,69])
                if region == 2:
                    self.assertGreater(pitches.count(48), len(pitches)/2)
                if region == 4:
                    self.assertGreater(max(pans)-min(pans), 1.5)
                if region == 5:
                    self.assertGreater(abs(pitches[0]-pitches[1]), 19)

    def test_latest_request_on_time_wins_even_when_host_observes_bar_late(self):
        engine = PerformanceEngine(self.config)
        engine.advance(0)
        for step in range(1,48):
            if step in (11, 41):
                engine.set_group('B', 1 if step == 11 else 4, step*self.tick)
            engine.advance(step*self.tick)
            self.assertEqual(engine.last_b_note[2], 0)
        # A third request arrives 2 ms AFTER the bar line, before the next host tick.
        bar = 48*self.tick
        engine.set_group('B', 5, bar+.002)
        engine.advance(bar+.005)
        self.assertEqual(engine.last_b_note[2], 4)
        for step in range(49,97):
            engine.advance(step*self.tick)
        self.assertEqual(engine.last_b_note[2], 5)
        self.assertEqual(engine.advance(2*bar), [])

    def test_live_transport_holds_tempo_in_dropout_and_recovers_on_grid(self):
        scheduler = PerformanceScheduler(self.config)
        scheduler.start(0)
        for i in range(700):
            at = i/100
            scheduler.update('A', [0]*6, [True]*6, 0)
            valid = [j == (0 if i < 200 else 5) and not 200 <= i < 370 for j in range(6)]
            scheduler.update('B', [0]*6, valid, 0)
            messages = scheduler.advance(at)
            if 200 <= i < 370:
                self.assertFalse(any('noteTrigger' in msg and msg[1] == 1001 for _, msg in messages))
            if i == 400:
                self.assertEqual(scheduler.engine.last_b_note[2], 0)
            if i == 534:
                self.assertEqual(scheduler.engine.last_b_note[2], 5)
        self.assertFalse(scheduler.b_muted)

    def test_radar_rest_has_no_current_note_for_a_blink(self):
        engine = PerformanceEngine(self.config)
        engine.set_group('B', 1, 0)
        engine.set_performance(True, 0)
        engine.advance(0)
        self.assertEqual(engine.accept_blink('B', dict(event_id=1, valid=True, onset_t=.28, t=.3), .3), [])
        self.assertEqual(engine.blinks[-1]['reason'], 'no_current_b_note')

    def test_blink_on_outgoing_voice_preserves_next_downbeat(self):
        engine = PerformanceEngine(self.config)
        engine.set_performance(True, 0)
        for tick in range(46):
            engine.advance(tick*self.tick)
        bar = 48*self.tick
        engine.set_group('B', 5, bar-.1)
        blink_at = bar-.08
        commands = engine.accept_blink('B', dict(event_id=1, valid=True, onset_t=blink_at, t=blink_at), blink_at)
        self.assertEqual(commands[0][1][2:4], ['trembleSlot', 7])
        self.assertGreater(engine.b_tremble_until, bar)
        engine.advance(bar)
        self.assertEqual(engine.last_b_note, (bar, 78, 5))
