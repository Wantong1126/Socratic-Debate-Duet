"""Developer check: the real audio receiver rejects bad controls and stops cleanly.

Output is muted. This does not judge sound quality or physiological association.
Run from repository root: python -m scripts.dev.check_audio
"""
import json
import os
from pathlib import Path
import time

from src.sdd.association_check import load_processing
from src.sdd.blink_protocol import BLINK_ADDRESS, BLINK_CANCEL_ADDRESS, blink_packet
from src.sdd.mapping_audition import ROOT, fresh_alpha_check_output, start_receiver, _terminate_receiver
from src.sdd.music_mapping import MUSIC_ADDRESS, MusicMapping, load_config, music_packet
from src.sdd.reimagination import ReimaginationOscSender, ReimaginationControlMessage
from src.sonification.protocol import OrganismControlSender, OrganismVoicingFrame


def main():
    os.chdir(ROOT)
    output = fresh_alpha_check_output(ROOT/'reports/dev/audio_check')
    output.mkdir(parents=True)
    os.environ['SDD_AUDITION_SILENT'] = '1'
    process, log, port, _ = start_receiver(output/'receiver.log')
    sender = OrganismControlSender(port=port)
    invitation = ReimaginationOscSender(client=sender.client)
    sound = load_config()
    analysis = load_processing(ROOT/'config/association_check.json')
    sid = 'association-runtime'
    reference = MusicMapping('colour', sound).update(0, 0)
    music = music_packet(sid, 0, reference['controls'])
    rejected_music = [music, music[:-1], (*music[:-1], float('nan'))]
    for index, value in ((0, 1), (1, 'wrong-session'), (3, .6), (4, float('nan')),
                         (4, float('inf')), (9, .8), (12, 3)):
        bad = list(music); bad[2] = 1; bad[index] = value
        rejected_music.append(bad)
    packet = blink_packet(sid, 'candidate-one', 0, 0, analysis['association']['blink']['envelope'])
    rejected = [packet, packet[:-1]]
    for index, value in ((0, 1), (1, 'wrong-session'), (4, .6), (5, float('nan')), (7, 0)):
        bad = list(packet); bad[2] = 'invalid-'+str(index); bad[3] = 1; bad[index] = value
        rejected.append(bad)
    try:
        sender.send_voicing(OrganismVoicingFrame.from_active(reference['frequencies_hz'], reference['note_weights']))
        sender.send(sound['fixed_frame'])
        sender.client.send_message(MUSIC_ADDRESS, music)
        for bad in rejected_music:
            sender.client.send_message(MUSIC_ADDRESS, bad)
        sender.client.send_message(BLINK_ADDRESS, packet)
        for bad in rejected:
            sender.client.send_message(BLINK_ADDRESS, bad)
        sender.client.send_message(BLINK_CANCEL_ADDRESS, [0, sid])
        # Events remain finite and do not refresh the existing frame watchdog.
        started = time.monotonic()
        seq = 1
        while time.monotonic()-started < 3:
            now = time.monotonic()
            sender.client.send_message(MUSIC_ADDRESS, music_packet(sid, seq, reference['controls']))
            invitation.send(ReimaginationControlMessage(sid, 'explicit-test', 'A', seq, now, .4), now=now)
            sender.client.send_message(BLINK_ADDRESS, blink_packet(sid, 'candidate-'+str(seq), seq, 0,
                analysis['association']['blink']['envelope']))
            seq += 1
            time.sleep(.2)
        sender.client.send_message('/sdd/music/v1/inspect', [])
        time.sleep(.3)
        sender.send_stop()
        process.wait(timeout=12)
    finally:
        if process.poll() is None:
            sender.send_stop()
            try:
                process.wait(timeout=12)
            except Exception:
                _terminate_receiver(process)
        sender.close(); log.close()
    text = (output/'receiver.log').read_text(encoding='utf-8', errors='replace')
    assert process.returncode == 0 and 'MAPPING_AUDITION_COMPLETE' in text, text[-2000:]
    assert 'ERROR:' not in text and 'FAILURE IN SERVER' not in text
    assert text.count('BLINK_EVENT_REJECTED') == len(rejected)
    assert text.count('MUSIC_CONTROL_REJECTED') == len(rejected_music)
    assert text.count('BLINK_EVENT_ACCEPTED candidate-one') == 1
    assert 'BLINK_CANCELLED' in text and 'timedOut=true' in text
    trees = text.split('NODE TREE Group 0')[1:]
    assert len(trees) >= 3
    assert '1001 eegOrganismV2HarmonicField' in trees[0] and '1001 eegOrganismV2HarmonicField' in trees[1]
    assert '1001 eegOrganismV2HarmonicField' not in trees[-1]
    result = dict(passed=True, duplicate_event_accepted_once=True, invalid_events_rejected=len(rejected),
        invalid_music_packets_rejected=len(rejected_music),
        original_music_frame_compatible=True, events_do_not_refresh_watchdog=True,
        persistent_synth_nodes=1, cancel_verified=True, stop_released=True,
        listening='not assessed; output muted')
    (output/'result.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(str(output.resolve()))
    print(json.dumps(result))


if __name__ == '__main__':
    main()
