"""Fit a 6→8→3→8→6 autoencoder and export numerical parameters as JSON."""
import uuid

import numpy as np
from sklearn.neural_network import MLPRegressor

SCALE_FLOORS = np.array([0.15, 0.06] * 3)
ADAPT_WINDOWS = 12
ERROR_FLOOR = 0.25


def train(features):
    values = np.asarray(features, dtype=float)
    if values.ndim != 2 or values.shape[0] < 30 or values.shape[1] != 6 or not np.isfinite(values).all():
        raise ValueError("At least 30 finite six-feature windows are required")
    mean = values.mean(axis=0)
    scale = np.maximum(values.std(axis=0), SCALE_FLOORS)
    normalized = (values - mean) / scale
    net = MLPRegressor(hidden_layer_sizes=(8, 3, 8), activation="tanh", solver="adam",
                       learning_rate_init=0.01, random_state=42, max_iter=400, tol=0.0002)
    net.fit(normalized, normalized)
    errors = np.mean((normalized - net.predict(normalized)) ** 2, axis=1)
    if not np.isfinite(errors).all():
        raise ValueError("Autoencoder training produced nonfinite errors")
    threshold = float(np.quantile(errors, 0.95))
    artifact = {
        "metadata": {
            "version": "cal-" + uuid.uuid4().hex[:12], "samples": len(values),
            "mean": mean.tolist(), "scale": scale.tolist(), "scale_floors": SCALE_FLOORS.tolist(),
            "threshold": threshold, "error_scale": max(ERROR_FLOOR, threshold),
        },
        "weights": [value.tolist() for value in net.coefs_],
        "biases": [value.tolist() for value in net.intercepts_],
    }
    return artifact


def adapt(features, starter):
    values = np.asarray(features, dtype=float)
    if values.ndim != 2 or values.shape[0] < ADAPT_WINDOWS or values.shape[1] != 6 or not np.isfinite(values).all():
        raise ValueError(f"At least {ADAPT_WINDOWS} finite resting windows are required")
    meta = starter["metadata"]
    normalized = (values - meta["mean"]) / meta["scale"]
    hidden = normalized
    for weights, biases in zip(starter["weights"][:-1], starter["biases"][:-1]):
        hidden = np.tanh(hidden @ np.asarray(weights) + biases)
    design = np.column_stack((hidden, np.ones(len(hidden))))
    original = np.vstack((starter["weights"][-1], starter["biases"][-1]))
    # Adapt the output layer while penalizing departures from its pretrained weights.
    delta = np.linalg.solve(
        design.T @ design + 4 * np.eye(design.shape[1]),
        design.T @ (normalized - design @ original),
    )
    final = original + delta
    errors = np.mean((normalized - design @ final) ** 2, axis=1)
    threshold = float(np.quantile(errors, 0.95))
    return {
        "metadata": meta | {
            "version": "live-" + uuid.uuid4().hex[:12], "kind": "adapted", "samples": len(values),
            "threshold": threshold, "error_scale": max(ERROR_FLOOR, threshold),
        },
        "weights": [*starter["weights"][:-1], final[:-1].tolist()],
        "biases": [*starter["biases"][:-1], final[-1].tolist()],
    }


def predict(features, artifact):
    meta = artifact["metadata"]
    original = (np.asarray(features) - meta["mean"]) / meta["scale"]
    output = original
    for index, (weights, biases) in enumerate(zip(artifact["weights"], artifact["biases"])):
        output = output @ np.asarray(weights) + biases
        if index < 3:
            output = np.tanh(output)
    return float(np.mean((original - output) ** 2))


def map_score(error, artifact):
    meta = artifact["metadata"]
    return round(float(np.clip(100 * (error - meta["threshold"]) / meta["error_scale"], 0, 100)))
