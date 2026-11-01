"""The frame, persistent voice and receiver contracts used by the current player."""
from pathlib import Path
import math
import threading
import time
import unittest
from pythonosc.dispatcher import Dispatcher
from pythonosc.osc_server import ThreadingOSCUDPServer
from src.sonification.protocol import (
    ORGANISM_FRAME_ADDRESS, ORGANISM_PARAMETER_ORDER, ORGANISM_PROTOCOL_VERSION,
    ORGANISM_VOICE_CAPACITY, ORGANISM_VOICING_ADDRESS, ORGANISM_VOICING_PARAMETER_ORDER,
    OrganismControlFrame, OrganismControlSender, OrganismVoicingFrame)
ROOT = Path(__file__).resolve().parents[1]


class RecordingClient:
    def __init__(self): self.messages = []
    def send_message(self, address, values): self.messages.append((address, tuple(values)))


class AudioProtocolTests(unittest.TestCase):
    def test_versioned_frame_order_length_address_and_one_packet(self):
        values = [index / 10 for index in range(9)]
        frame = OrganismControlFrame.from_values(values)
        self.assertEqual(ORGANISM_PROTOCOL_VERSION, 2)
        self.assertEqual(frame.version, 2)
        self.assertEqual(ORGANISM_FRAME_ADDRESS, "/eeg/organism/v2/frame")
        self.assertEqual(ORGANISM_PARAMETER_ORDER, (
            "energy", "centroid", "mobility", "spectral_entropy", "novelty",
            "delta", "theta", "alpha", "beta",
        ))
        self.assertEqual(len(frame.as_osc_values()), 9)
        client = RecordingClient()
        sender = OrganismControlSender(client=client)
        sender.send(frame)
        self.assertEqual(client.messages, [
            (ORGANISM_FRAME_ADDRESS, tuple(values))
        ])


    def test_actual_udp_transport_is_one_nine_value_frame_packet(self):
        received = []
        dispatcher = Dispatcher()
        dispatcher.map(
            ORGANISM_FRAME_ADDRESS,
            lambda address, *values: received.append((address, values)),
        )
        server = ThreadingOSCUDPServer(("127.0.0.1", 0), dispatcher)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        sender = OrganismControlSender("127.0.0.1", server.server_address[1])
        try:
            sender.send(OrganismControlFrame.from_values([0.1] * 9))
            deadline = time.monotonic() + 2
            while not received and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(len(received), 1)
            self.assertEqual(received[0][0], ORGANISM_FRAME_ADDRESS)
            self.assertEqual(len(received[0][1]), 9)
            self.assertTrue(all(
                abs(value - 0.1) < 1e-6 for value in received[0][1]
            ))
        finally:
            sender.close()
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


    def test_frame_is_finite_clamped_and_strict(self):
        frame = OrganismControlFrame.from_values([
            -2, 2, math.nan, math.inf, -math.inf, 0.1, 0.2, 0.3, 0.4
        ])
        self.assertEqual(frame.as_osc_values()[:5], (0.0, 1.0, 0.0, 0.0, 0.0))
        self.assertTrue(all(
            math.isfinite(value) and 0 <= value <= 1
            for value in frame.as_osc_values()
        ))
        with self.assertRaises(ValueError):
            OrganismControlFrame.from_values([0] * 8)
        with self.assertRaises(ValueError):
            OrganismControlFrame.from_mapping({"energy": 0.5})


    def test_receiver_stores_nine_values_has_watchdog_and_safe_stop(self):
        source = (ROOT / "sound" / "eeg_organism_v2_receiver.scd").read_text(
            encoding="utf-8"
        )
        for token in (
            "message.size == 10", "values.copyRange(5, 8)",
            "state[\\lastFrame]", "state[\\watchdog]",
            "'/eeg/organism/v2/frame'", "'/eeg/organism/v2/stop'",
            "\\masterEnergy, values[0]", "\\transportAlive, 1",
            "effectiveHz=", "interval=", "age=",
        ):
            self.assertIn(token, source)
        self.assertNotIn("s.quit", source)
        self.assertNotIn("Server.killAll", source)


    def test_v2_exact_harmonics_extend_beta_without_changing_fundamental(self):
        config = (ROOT / "config" / "eeg_organism_v2.scd").read_text(
            encoding="utf-8"
        )
        self.assertIn("[1, 2, 3]", config)
        self.assertIn("[4, 5, 6]", config)
        self.assertIn("[7, 9, 12]", config)
        self.assertIn("[24, 36, 48]", config)
        self.assertNotIn("fundamental:", config)
        core = (ROOT / "sound" / "eeg_harmonic_field_v2_core.scd").read_text(
            encoding="utf-8"
        )
        self.assertIn("weightedShapes.collect(_.squared)", core)
        self.assertIn("\\transportAlive", core)


    def test_voicing_contract_is_separate_fixed_width_and_frame_is_unchanged(self):
        self.assertEqual(ORGANISM_FRAME_ADDRESS, "/eeg/organism/v2/frame")
        self.assertEqual(len(ORGANISM_PARAMETER_ORDER), 9)
        self.assertEqual(ORGANISM_VOICING_ADDRESS, "/eeg/organism/v2/voicing")
        self.assertEqual(ORGANISM_VOICE_CAPACITY, 6)
        self.assertEqual(len(ORGANISM_VOICING_PARAMETER_ORDER), 12)

        client = RecordingClient()
        sender = OrganismControlSender(client=client)
        control = OrganismControlFrame.from_values([0.5] * 9)
        voicing = OrganismVoicingFrame.from_active((98.0, 146.8), (0.6, 0.4))
        sender.send(control)
        sender.send_voicing(voicing)
        self.assertEqual(client.messages[0], (
            ORGANISM_FRAME_ADDRESS, control.as_osc_values()
        ))
        self.assertEqual(client.messages[1], (
            ORGANISM_VOICING_ADDRESS, voicing.as_osc_values()
        ))
        self.assertEqual((sender.frame_count, sender.voicing_count), (1, 1))


    def test_voicing_is_finite_bounded_padded_and_requires_active_weight(self):
        voicing = OrganismVoicingFrame.from_active(
            (20.0, 700.0), (-1.0, 2.0), inactive_frequency_hz=65.41
        )
        self.assertEqual(voicing.frequencies_hz[:2], (40.0, 500.0))
        self.assertEqual(voicing.weights[:2], (0.0, 1.0))
        self.assertEqual(len(voicing.as_osc_values()), 12)
        self.assertEqual(voicing.weights[2:], (0.0, 0.0, 0.0, 0.0))
        for invalid in (math.nan, math.inf, -math.inf, "bad"):
            with self.assertRaises(ValueError):
                OrganismVoicingFrame.from_active((invalid,), (1.0,))
        with self.assertRaises(ValueError):
            OrganismVoicingFrame.from_active((98.0,), (0.0,))
        with self.assertRaises(ValueError):
            OrganismVoicingFrame.from_active((98.0,) * 7, (1.0,) * 7)


    def test_receiver_updates_only_inactive_bank_without_allocating_nodes(self):
        receiver = (
            ROOT / "sound" / "eeg_organism_v2_receiver.scd"
        ).read_text(encoding="utf-8")
        self.assertIn("'/eeg/organism/v2/voicing'", receiver)
        self.assertIn("message.size == 13", receiver)
        self.assertIn("nextBank = 1 - state[\\activeVoicingBank]", receiver)
        self.assertIn("synth.setn(\\voiceFrequenciesA", receiver)
        self.assertIn("synth.setn(\\voiceFrequenciesB", receiver)
        self.assertIn("synth.set(\\voicingBank, nextBank)", receiver)
        callback = receiver.split(
            "OSCdef(\\eegOrganismV2Voicing", 1
        )[1].split("OSCdef(\\eegOrganismV2Stop", 1)[0]
        for constructor in (
            "Synth(", "Synth.new(", "Synth.tail(", "Synth.head(",
            "Group(", "Group.new(", "Group.tail(", "Group.head(",
            "Buffer(", "Buffer.", "Routine(",
        ):
            self.assertNotIn(constructor, callback)
        self.assertEqual(receiver.count("Synth.tail("), 1)
        self.assertEqual(receiver.count("Group.tail("), 1)


    def test_core_has_two_persistent_banks_polyphony_norm_and_crossfade(self):
        config = (ROOT / "config" / "eeg_organism_v2.scd").read_text(
            encoding="utf-8"
        )
        core = (
            ROOT / "sound" / "eeg_harmonic_field_v2_core.scd"
        ).read_text(encoding="utf-8")
        for token in (
            "voiceCapacity: 6", "voicingCrossfade: 1.35",
            "polyphonySafetyTrim: 0.82",
        ):
            self.assertIn(token, config)
        for token in (
            "\\voiceFrequenciesA", "\\voiceFrequenciesB",
            "\\voiceWeightsA", "\\voiceWeightsB",
            "weights.collect(_.squared).sum", "XFade2.ar(sourceA, sourceB",
            "Limiter.ar(", "\\transportAlive",
        ):
            self.assertIn(token, core)
        self.assertNotIn("LFNoise", core)
        self.assertNotIn("Dust", core)
        self.assertNotIn("Impulse", core)



if __name__ == "__main__":
    unittest.main()
