"""Stateless MQTT shared subscriber. Each job contains its whole sensor window."""
import json
import logging
import os
from queue import Empty, Queue, Full
import time

from redis import Redis
from redis.exceptions import RedisError

from common.contracts import JOB_LIMIT, PREFIX, WATCH, WORKERS, client, connect, decode, encode, publish
from common.features import extract
from worker.model import map_score, predict

LOG = logging.getLogger(__name__)


def process(job, worker, db, cache):
    start = time.perf_counter()
    features, quality, flags = extract(job)
    version = job["model_version"]
    score = inference = None
    if features is not None and version:
        if cache.get("version") != version:
            payload = db.get(f"model:{WATCH}:{version}")
            if payload:
                cache.update(artifact=json.loads(payload), version=version)
        if cache.get("version") == version:
            predict_start = time.perf_counter()
            error = predict(features, cache["artifact"])
            inference = (time.perf_counter() - predict_start) * 1000
            score = map_score(error, cache["artifact"])
        else:
            flags.append("Model unavailable")
    elif features is not None:
        flags.append("Calibration required")
    return {
        **{key: job[key] for key in ("v", "device_id", "boot_id", "session_id", "calibration_id",
                                    "job_seq", "window_end_seq", "model_version")},
        "worker_id": worker, "quality_ok": features is not None, "quality_score": quality,
        "quality_flags": flags, "features": features, "deviation_score": score,
        "inference_ms": inference, "processing_ms": (time.perf_counter() - start) * 1000,
    }


def main():
    logging.basicConfig(level=logging.INFO)
    worker = os.environ["WORKER_ID"]
    if worker not in WORKERS:
        raise ValueError("Invalid worker ID")
    db = Redis.from_url(os.getenv("VALKEY_URL", "redis://valkey:6379"), socket_timeout=1)
    connection = client(worker)
    queue = Queue(maxsize=3)
    status = f"status/{worker}"
    connection.will_set(PREFIX + status, encode({"device_id": worker, "state": "offline"}), 1, True)

    def on_connect(conn, userdata, flags, reason, properties):
        if reason.is_failure:
            LOG.error("MQTT connection refused: %s", reason)
            return
        conn.subscribe("$share/inference-workers/" + PREFIX + "jobs/+", 1)
        LOG.info("%s connected", worker)

    def on_message(conn, userdata, message):
        if message.topic == PREFIX + f"jobs/{WATCH}" and not message.retain:
            try:
                queue.put_nowait((time.monotonic(), message.payload))
            except Full:
                LOG.warning("Worker queue full; dropping superseded job")

    connection.on_connect = on_connect
    connection.on_message = on_message
    connect(connection)
    last_heartbeat = 0
    cache = {}
    while True:
        now = time.monotonic()
        if now - last_heartbeat >= 1 and publish(
            connection, status, encode({"device_id": worker, "state": "online"}), expiry=3, retain=True
        ):
            last_heartbeat = now
        try:
            at, payload = queue.get(timeout=0.2)
        except Empty:
            continue
        if time.monotonic() - at >= 2:
            continue
        try:
            job = decode(payload, JOB_LIMIT)
            if job.get("v") != 1 or job.get("device_id") != WATCH:
                continue
            result = process(job, worker, db, cache)
            publish(connection, f"results/{WATCH}", encode(result), expiry=3)
        except (ValueError, KeyError, TypeError, IndexError, RedisError, RecursionError) as error:
            LOG.warning("Could not process job: %s", error)


if __name__ == "__main__":
    main()
