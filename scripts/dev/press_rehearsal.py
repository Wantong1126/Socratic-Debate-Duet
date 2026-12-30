"""One minute of fixture inputs through the formal scheduler and phone transport."""
import json
from pathlib import Path
import tempfile
import time

from src.sdd.duet_audio import DuetAudio
from src.sdd.duet_performance import _wait_for_replay
from src.sdd.mapping_audition import keypress
from src.sdd.performance import ROOT, PerformanceScheduler, load_performance_config


def frames(music, scheduler=PerformanceScheduler):
    fixture = json.loads((ROOT/'config/performance_selection_fixture.json').read_text())
    player = scheduler(music, fixture['seed'])
    yield 0., player.start(0.)
    for i in range(1, 6001):
        at = i / 100
        if i == 1 or i % 500 == 0:
            for role in 'AB':
                stage = 'switch' if (i // 500) % 2 else 'initial'
                player.update(role, **fixture['checkpoints'][role][stage], jaw=.4)
        yield at, player.advance(at)


def main():
    music = load_performance_config(ROOT/'config/performance.json')
    with tempfile.TemporaryDirectory() as folder:
        audio = DuetAudio(Path(folder), music)
        try:
            origin = time.monotonic()
            for at, rows in frames(music):
                if not _wait_for_replay(audio, origin, at, keypress):
                    break
                audio.send(at, rows)
        finally:
            audio.close()


if __name__ == '__main__':
    main()
