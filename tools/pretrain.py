"""Build the starter JSON from local PhysioNet v1.0.1 stress-session CSV folders."""
import argparse
from datetime import datetime
from pathlib import Path

import numpy as np

from common.contracts import BATCH_SIZE, RATE, WINDOW_BATCHES
from common.features import shape_features
from worker.model import train


def baseline_windows(folder):
    def read_signal(name):
        with (folder / f"{name}.csv").open() as stream:
            start = datetime.fromisoformat(next(stream).strip())
            rate = float(next(stream))
            values = np.loadtxt(stream)
        return start, rate, values

    with (folder / "tags.csv").open() as stream:
        first_mark = datetime.fromisoformat(next(stream).strip())
        next_mark = datetime.fromisoformat(next(stream).strip())
    signals = [read_signal(name) for name in ("BVP", "EDA", "TEMP")]
    # Use the interior of the initial baseline in version-one stress sessions.
    stop = min(160, (next_mark - first_mark).total_seconds() - 10)
    duration = WINDOW_BATCHES * BATCH_SIZE / RATE
    for offset in np.arange(20, stop - duration, duration):
        segments = []
        for index, (start, rate, values) in enumerate(signals):
            first = round(((first_mark - start).total_seconds() + offset) * rate)
            end = first + round(duration * rate)
            if first < 0 or end > len(values):
                break
            segment = values[first:end]
            if index == 0:
                segment = np.interp(np.linspace(0, len(segment)-1, WINDOW_BATCHES * BATCH_SIZE),
                                    np.arange(len(segment)), segment)
            if not np.isfinite(segment).all():
                break
            segments.append(segment)
        if len(segments) == 3:
            yield shape_features(*segments)


def main():
    import json
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("subjects", type=Path, nargs="+")
    args = parser.parse_args()
    features = []
    for folder in args.subjects:
        windows = list(baseline_windows(folder))
        if not windows:
            raise ValueError(f"No complete baseline windows in {folder.name}")
        features.extend(windows)
    artifact = train(features)
    artifact["metadata"].update(
        version="physionet-rest-v1", kind="pretrained",
        dataset="PhysioNet wearable-device-dataset 1.0.1 (doi:10.13026/he0v-tf17)",
        dataset_subjects=[folder.name for folder in args.subjects],
    )
    args.output.write_text(json.dumps(artifact, allow_nan=False, separators=(",", ":")) + "\n")
    print(f"Pretrained on {len(features)} resting windows across {len(args.subjects)} subjects")


if __name__ == "__main__":
    main()
