"""Short envelope events on the existing Synth; separate from continuous EMA."""
import math

BLINK_ADDRESS = '/sdd/blink/v1/event'
BLINK_CANCEL_ADDRESS = '/sdd/blink/v1/cancel'


def blink_packet(session, event_id, seq, age, envelope, target=0):
    packet = (target, session, event_id, seq, age,
              *(envelope[k] for k in ('dip_db', 'rebound_db', 'dip_seconds',
                                    'rise_seconds', 'return_seconds')))
    validate_blink_packet(packet)
    return packet


def validate_blink_packet(packet, *, last_seq=-1, session=None, seen=()):
    if len(packet) != 10:
        raise ValueError('blink event requires 10 fields')
    target, sid, event, seq, age, *values = packet
    if target != 0 or not isinstance(sid, str) or not sid or not isinstance(event, str) or not event:
        raise ValueError('blink target/session/event identity invalid')
    if (session is not None and sid != session) or event in seen:
        raise ValueError('blink session mismatch or duplicate event')
    if isinstance(seq, bool) or not isinstance(seq, int) or not last_seq < seq <= 2147483647:
        raise ValueError('blink sequence stale or invalid')
    ranges = ((0, .5), (-6, 0), (0, 1.5), (.02, .3), (.02, .5), (.02, .6))
    for value, (low, high) in zip([age, *values], ranges):
        if not isinstance(value, (int, float)) or not math.isfinite(value) or not low <= value <= high:
            raise ValueError('blink age/envelope out of range')
    return True
