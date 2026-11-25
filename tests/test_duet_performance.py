import math
from pathlib import Path
import unittest

import numpy as np

from src.sdd.association_check import load_processing
from src.sdd.duet_acquisition import ROLES
from src.sdd.duet_performance import DuetPerformance, ReplayComparison
from src.sdd.performance import load_performance_config


class DuetCalibrationIntegrationTests(unittest.TestCase):
    def test_eog_baseline_finishes_before_first_bite_with_only_one_inlet(self):
        root = Path(__file__).resolve().parents[1]
        config = load_processing(root/'config/association_check.json')
        duet = DuetPerformance(config, load_performance_config(), 8, ReplayComparison(),
                               sound=lambda *_: None, prompt=lambda *_, **__: None)
        rate = 250.

        def raw(first, end):
            stamps = np.arange(first, end)/rate
            samples = np.column_stack([np.sin(2*math.pi*(2+index)*stamps) for index in range(8)])
            duet.raw(float(stamps[-1]), dict(participant_id='A', sample_rate=rate,
                channels=ROLES, units=['uV']*8, samples=samples,
                acquisition_quality=dict(mapped_sampled_at=stamps)))

        raw(0, 10)
        duet.stage = 'alpha'
        duet.action(.1, ' ')
        end = round((duet.stage_at+duet.eog_end)*rate)
        for first in range(25, end, 25):
            raw(first, min(first+25, end))
        blink = duet.signals['A'].body['blink']
        blink.freeze()
        self.assertEqual(blink.calibration_reason, '')
        self.assertIsNotNone(blink.bounds)
        self.assertIsNone(blink.pending)
        self.assertEqual(blink.events, [])
        self.assertEqual(duet._body_phases('A', duet.stage_at+duet.eog_end+.01),
                         ('calibration_bite', None))
        self.assertNotIn('B', duet.signals)
