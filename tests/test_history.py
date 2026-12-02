import unittest

from admin.history import summarize
from common.contracts import encode


def row(at, score, model="test"):
    return encode({"received_ms": at, "command": score, "model_version": model, "session_id": "one"}).encode()


class HistoryTests(unittest.TestCase):
    def test_sustained_elevation_and_sampled_return(self):
        rows = [row(1000, 4), row(2000, 6), row(3000, 5),
                row(16000, 45), row(17000, 56), row(18000, 37),
                row(31000, 8), row(32000, 3), row(33000, 4),
                row(34000, -1), row(36000, 100)]
        result = summarize(rows, 0, 35000)
        self.assertEqual(result["summary"]["count"], 9)
        self.assertEqual(result["summary"]["episodes"], [
            {"start": 16000, "end": 18000, "peak": 56, "samples": 3, "return_at": 31000},
        ])

    def test_isolated_spike_and_missing_or_changed_model_do_not_imply_recovery(self):
        initial = [row(1000, 0), row(2000, 100), row(3000, 1)]
        elevated = [row(16000, 60), row(17000, 70), row(18000, 55)]
        after_gap = [row(66000, 0), row(67000, 2), row(68000, 3)]
        after_switch = [row(31000, 0, "other"), row(32000, 2, "other"), row(33000, 3, "other")]
        for after in (after_gap, after_switch):
            episodes = summarize(initial + elevated + after, 0, 70000)["summary"]["episodes"]
            self.assertEqual(len(episodes), 1)
            self.assertIsNone(episodes[0]["return_at"])

    def test_sparse_fresh_readings_can_show_a_return(self):
        elevated = [row(1000, 60), row(2000, 70), row(3000, 55)]
        sparse = [row(16000, 1), row(24000, 30), row(32000, 3)]
        result = summarize(elevated + sparse, 0, 40000)
        self.assertEqual(result["summary"]["episodes"][0]["return_at"], 16000)
