import unittest

from common.contracts import encode, raw_batch, result_valid
from tools.replay import batch


class RawContracts(unittest.TestCase):
    def test_accepts_both_producers(self):
        synthetic = batch("test", 0)
        self.assertTrue(raw_batch(encode(synthetic).encode())["synthetic"])
        del synthetic["synthetic"]
        self.assertNotIn("synthetic", raw_batch(encode(synthetic).encode()))

    def test_rejects_bad_wire_data(self):
        for patch in (
            {"sample_rate_hz": 99}, {"seq": True}, {"ir": [0] * 24}, {"gsr": [4096] * 25},
            {"device_id": "watch-02"}, {"boot_id": "bad id"}, {"temp_c": None},
            {"valid": {"ppg": True, "gsr": True, "temp": 1}},
        ):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                raw_batch(encode(batch("test", 0) | patch).encode())
        with self.assertRaises(ValueError):
            raw_batch(b" " * 4097)
        for token in ("NaN", "Infinity", "1e309"):
            with self.subTest(token=token), self.assertRaises(ValueError):
                raw_batch((encode(batch("test", 0))[:-1] + ',"extra":' + token + '}').encode())

    def test_score_is_only_allowed_for_quality_window_with_model(self):
        result = {"features": [0.35, 0.13, -0.2, 0.23, 0.32, 0.05], "quality_ok": True, "quality_score": 0.8,
                  "quality_flags": [], "deviation_score": 30, "processing_ms": 2, "inference_ms": 0.1,
                  "model_version": "cal-test"}
        self.assertTrue(result_valid(result))
        for patch in ({"deviation_score": 101}, {"quality_ok": False}, {"model_version": None},
                      {"processing_ms": float("nan")}, {"features": [1, 2, 3, 4, 5, 6]}):
            with self.subTest(patch=patch):
                self.assertFalse(result_valid(result | patch))
