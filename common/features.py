"""Quality checks and comparable short-window features across wearable devices."""
import numpy as np

from common.contracts import BATCH_SIZE, MAX_INTERPOLATED_SAMPLES, RATE, WINDOW_BATCHES, WINDOW_SAMPLES


def shape_features(ppg, gsr, temperature):
    """Describe within-window shape using dimensionless changes and variation."""
    features = []
    for values in (ppg, gsr, temperature):
        values = np.asarray(values, dtype=float)
        span = np.ptp(values)
        if span <= 1e-9:
            features.extend((0.0, 0.0))
            continue
        normalized = (values - np.min(values)) / span
        edge = max(1, len(values) // 4)
        features.extend((
            float(normalized[-edge:].mean() - normalized[:edge].mean()),
            float(np.std(normalized)),
        ))
    return features


def extract(job):
    batches = job["batches"]
    if len(batches) != WINDOW_BATCHES or job["sample_count"] != WINDOW_SAMPLES or job["sample_rate_hz"] != RATE:
        return None, 0.0, ["Incomplete window"]
    flags = []
    ir, red, gsr = (
        np.asarray([value for batch in batches for value in batch[field]], dtype=float)
        for field in ("ir", "red", "gsr")
    )
    if not all(len(values) == WINDOW_SAMPLES for values in (ir, red, gsr)):
        return None, 0.0, ["Incomplete window"]
    if not all(batch["valid"]["ppg"] for batch in batches) or np.min(ir) < 4000 or np.min(red) < 1000:
        flags.append("Poor PPG contact")
    if max(np.max(ir), np.max(red)) >= 260000:
        flags.append("Clipped PPG")
    if not all(batch["valid"]["gsr"] for batch in batches) or np.any((gsr <= 0) | (gsr >= 4095)):
        flags.append("Invalid GSR")
    temperatures = [batch["temp_c"] for batch in batches]
    if any(
        not batch["valid"]["temp"] or temp is None or not 15 <= temp <= 50 or batch["temp_age_ms"] > 1500
        for batch, temp in zip(batches, temperatures)
    ):
        flags.append("Invalid or stale temperature")
    if flags:
        return None, 0.0, flags
    first_samples = np.asarray([batch["first_sample"] for batch in batches], dtype=np.int64)
    gaps = np.diff(first_samples) - BATCH_SIZE
    interpolated = int(gaps.sum())
    if np.any(gaps < 0) or interpolated > MAX_INTERPOLATED_SAMPLES:
        return None, 0.0, ["Incomplete window"]
    if interpolated:
        sample_indices = (first_samples[:, None] - first_samples[0] + np.arange(BATCH_SIZE)).ravel()
        target = np.arange(sample_indices[-1] - WINDOW_SAMPLES + 1, sample_indices[-1] + 1)
        ir = np.interp(target, sample_indices, ir)
        gsr = np.interp(target, sample_indices, gsr)
    amplitude = float(np.percentile(ir, 95) - np.percentile(ir, 5))
    if amplitude < 70:
        return None, 0.0, ["Weak optical variation"]
    notes = [f"Interpolated {interpolated} samples"] if interpolated else []
    # Average EDA at 4 Hz to match the public training recordings.
    features = shape_features(ir, gsr.reshape(WINDOW_BATCHES, BATCH_SIZE).mean(axis=1), temperatures)
    quality = min(1.0, 0.7 + 0.3 * (amplitude - 70) / 430)
    return features, quality, notes
