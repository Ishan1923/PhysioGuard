import time
import unittest
from unittest.mock import AsyncMock, patch

from admin.main import STARTER, Coordinator
from common.contracts import WATCH, encode
from tools.replay import batch
from worker.model import ADAPT_WINDOWS


class Decisions(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        with patch.dict("os.environ", {"MQTT_PASSWORD": "unit-only"}):
            self.admin = Coordinator()
        self.admin.invalidate = AsyncMock()
        self.admin.set_command = AsyncMock()
        self.pipe = self.admin.db.pipeline()
        self.pipe.execute = AsyncMock(return_value=[])
        self.admin.db.pipeline = lambda **kwargs: self.pipe

    async def test_gap_duplicate_and_invalid_sample_clear_live_window(self):
        now = time.monotonic()
        for seq in range(39):
            await self.admin.raw(encode(batch("test", seq)).encode(), now + seq * 0.25)
        self.assertEqual(len(self.admin.buffer), 39)
        await self.admin.raw(encode(batch("test", 38)).encode(), now + 9.6)
        self.assertEqual(self.admin.count["duplicate_batches"], 1)
        await self.admin.raw(encode(batch("test", 40)).encode(), now + 10)
        self.assertEqual(len(self.admin.buffer), 1)
        self.admin.invalidate.assert_awaited()
        await self.admin.raw(encode(batch("test", 41, True)).encode(), now + 10.25)
        self.assertFalse(self.admin.buffer)

    async def test_only_bounded_indexed_gaps_keep_the_buffer(self):
        now = time.monotonic()
        await self.admin.raw(encode(batch("test", 0)).encode(), now)
        one = batch("test", 1) | {"first_sample": 26, "dropped_samples": 1}
        await self.admin.raw(encode(one).encode(), now + 0.25)
        self.assertEqual(len(self.admin.buffer), 2)
        self.assertEqual(self.admin.count["interpolated_samples"], 1)
        self.admin.invalidate.assert_not_awaited()
        excessive = batch("test", 2) | {"first_sample": 53, "dropped_samples": 3}
        await self.admin.raw(encode(excessive).encode(), now + 0.5)
        self.assertEqual(len(self.admin.buffer), 1)
        self.admin.invalidate.assert_awaited_once()

    async def test_live_resting_fit_activates_a_new_model(self):
        self.admin.ready = True
        self.admin.model = STARTER["metadata"]
        self.admin.cal_state = "training"
        features = [[0.02 * i, 0.2, -0.1, 0.3, 0.15, 0.4] for i in range(ADAPT_WINDOWS)]
        await self.admin.fit(self.admin.generation, features)
        self.assertEqual(self.admin.cal_state, "trained")
        self.assertEqual(self.admin.model["kind"], "adapted")
        self.assertTrue(self.admin.model["version"].startswith("live-"))
        self.admin.invalidate.assert_awaited_once()

    async def test_stale_and_duplicate_results_never_rewind(self):
        now = time.monotonic()
        self.admin.boot = "test"
        self.admin.model = {"version": "cal-test"}
        self.admin.issued.update({1: (now - 4, 40, "cal-test"), 2: (now, 44, "cal-test")})
        result = {"v": 1, "device_id": WATCH, "boot_id": "test", "session_id": self.admin.generation,
                  "calibration_id": "cal-test", "model_version": "cal-test", "job_seq": 2,
                  "window_end_seq": 44, "worker_id": "worker-01", "quality_ok": True, "quality_score": 1,
                  "quality_flags": [], "features": [0.35, 0.13, -0.2, 0.23, 0.32, 0.05], "deviation_score": 42,
                  "inference_ms": 1, "processing_ms": 2}
        await self.admin.accept(encode(result | {"job_seq": 1, "window_end_seq": 40}).encode(), now)
        await self.admin.accept(encode(result).encode(), now)
        await self.admin.accept(encode(result).encode(), now)
        self.admin.set_command.assert_awaited_once_with(42, now)
        self.assertEqual(self.admin.count["rejected_results"], 2)
        self.admin.result = None
        self.admin.command = -1
        snapshot = self.admin.snapshot()
        self.assertEqual(snapshot["command"], -1)
        self.assertEqual(snapshot["display_score"]["value"], 42)
        self.assertFalse(snapshot["display_score"]["fresh"])
        self.admin.reset_state()
        self.assertIsNone(self.admin.snapshot()["display_score"])

    async def test_production_discards_pending_training_without_changing_active_model(self):
        self.admin.ready = True
        self.admin.model = STARTER["metadata"]
        await self.admin.begin_calibration()
        generation = self.admin.generation
        self.assertEqual(self.admin.snapshot()["mode"], "training")
        self.admin.enter_production()
        self.assertEqual(self.admin.snapshot()["mode"], "production")
        features = [[0.02 * i, 0.2, -0.1, 0.3, 0.15, 0.4] for i in range(ADAPT_WINDOWS)]
        await self.admin.fit(generation, features)
        self.assertEqual(self.admin.model["version"], STARTER["metadata"]["version"])
