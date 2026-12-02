import json
from pathlib import Path
import unittest

from common.contracts import RATE, WINDOW_BATCHES, WINDOW_SAMPLES
from common.features import extract
from tools.replay import batch
from worker.model import ADAPT_WINDOWS, adapt, map_score, predict, train


def window(start, bad=False):
    return {"batches": [batch("test", i, bad) for i in range(start, start + WINDOW_BATCHES)],
            "sample_count": WINDOW_SAMPLES, "sample_rate_hz": RATE}


class QualityAndModel(unittest.TestCase):
    def test_rejects_bad_contact_stale_temperature_and_short_window(self):
        bad = window(0, True)
        self.assertIn("Poor PPG contact", extract(bad)[2])
        stale = window(0)
        stale["batches"][0]["temp_age_ms"] = 4000
        self.assertIn("Invalid or stale temperature", extract(stale)[2])
        stale["batches"].pop()
        self.assertEqual(extract(stale)[2], ["Incomplete window"])

    def test_only_two_missing_samples_are_interpolated(self):
        job = window(0)
        for sample_batch in job["batches"][2:]:
            sample_batch["first_sample"] += 2
        vector, _, flags = extract(job)
        self.assertEqual(len(vector), 6)
        self.assertEqual(flags, ["Interpolated 2 samples"])
        for sample_batch in job["batches"][2:]:
            sample_batch["first_sample"] += 1
        self.assertEqual(extract(job)[2], ["Incomplete window"])

    def test_live_adaptation_updates_pretrained_parameters(self):
        starter = json.loads((Path(__file__).resolve().parents[1] / "admin/starter_model.json").read_text())
        features = [extract(window(i * 4))[0] for i in range(ADAPT_WINDOWS)]
        updated = adapt(features, starter)
        self.assertEqual(updated["metadata"]["kind"], "adapted")
        self.assertEqual(updated["weights"][:-1], starter["weights"][:-1])
        self.assertNotEqual(updated["weights"][-1], starter["weights"][-1])
        for model in (starter, updated):
            self.assertIn(map_score(predict(features[0], model), model), range(101))

    def test_autoencoder_round_trip(self):
        resting = [extract(window(i * 4))[0] for i in range(60)]
        artifact = train(resting)
        self.assertEqual([len(weights) for weights in artifact["weights"]], [6, 8, 3, 8])
        normal = predict(resting[0], artifact)
        anomaly = predict([0.95, 0.04, -0.95, 0.01, 0.95, 0.01], artifact)
        self.assertLess(normal, anomaly)
        self.assertLess(map_score(normal, artifact), map_score(anomaly, artifact))
        with self.assertRaises(ValueError):
            train(resting[:29])
