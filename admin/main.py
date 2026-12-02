"""Single coordinator for fresh windows, calibration, and actuator authority."""
import asyncio
from collections import OrderedDict, defaultdict, deque
from contextlib import asynccontextmanager, suppress
import json
import logging
import os
from pathlib import Path
import time
import uuid

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from redis.asyncio import Redis
from redis.exceptions import RedisError

from common.contracts import (
    BATCH_SIZE, JOB_LIMIT, MAX_INTERPOLATED_SAMPLES, PREFIX, RATE, SERVO, WATCH, WATCH_KEY,
    WINDOW_BATCHES, WINDOW_SAMPLES, WORKERS,
    client, connect, decode, encode, integer, number, publish, raw_batch, result_valid,
)
from admin.history import summarize
from worker.model import ADAPT_WINDOWS, adapt

LOG = logging.getLogger(__name__)
METRICS = "metrics:session"
FRESH = 3
CAL_SECONDS = 75
STARTER = json.loads(Path(__file__).with_name("starter_model.json").read_text())


class Coordinator:
    def __init__(self):
        self.db = Redis.from_url(os.getenv("VALKEY_URL", "redis://valkey:6379"),
                                 socket_connect_timeout=1, socket_timeout=1)
        self.mqtt = client("admin")
        self.queue = asyncio.Queue(maxsize=128)
        self.lock = asyncio.Lock()
        self.count = defaultdict(int)
        self.nodes = {}
        self.last_status = {}
        self.ack = None
        self.job_seq = 0
        self.ready = False
        self.recovery = False
        self.mqtt_disconnected = False
        self.reset_state()

    def reset_state(self):
        self.generation = uuid.uuid4().hex
        self.boot = None
        self.retired_boots = deque(maxlen=32)
        self.buffer = deque(maxlen=48)
        self.receipts = deque(maxlen=10)
        self.issued = OrderedDict()
        self.latest = None
        self.latest_at = 0
        self.result = None
        self.result_at = 0
        self.last_display_score = None
        self.last_job = float("-inf")
        self.last_result_id = 0
        self.model = None
        self.cal_started = None
        self.cal_state = "idle"
        self.cal_features = []
        self.cal_detail = None
        self.smooth = None
        self.command = -1
        self.command_sent = float("-inf")
        self.wave = deque(maxlen=500)
        self.trend = deque(maxlen=160)
        self.ack = None

    async def clear_storage(self, history=False):
        keys = [
            WATCH_KEY + name for name in ("buffer", "latest_raw", "latest_result", "baseline", "command")
        ]
        keys += [key async for key in self.db.scan_iter(f"model:{WATCH}:*")]
        keys += [key async for key in self.db.scan_iter("node:*:heartbeat")]
        if history:
            keys.extend((WATCH_KEY + "history", WATCH_KEY + "main_history"))
        await self.db.delete(*keys, METRICS)

    def start_mqtt(self):
        loop = asyncio.get_running_loop()

        def enqueue(topic, payload, retained, expiry, at):
            try:
                self.queue.put_nowait((topic, payload, retained, expiry, at))
            except asyncio.QueueFull:
                self.count["queue_drops"] += 1
                self.recovery = True

        def on_connect(connection, userdata, flags, reason, properties):
            if reason.is_failure:
                LOG.error("MQTT connection refused: %s", reason)
                return
            connection.subscribe([(PREFIX + path, qos) for path, qos in (
                (f"raw/{WATCH}", 0), (f"results/{WATCH}", 1), ("status/+", 1), (f"ack/{SERVO}", 0)
            )])

        def on_message(connection, userdata, message):
            loop.call_soon_threadsafe(
                enqueue, message.topic.removeprefix(PREFIX), message.payload, message.retain,
                getattr(message.properties, "MessageExpiryInterval", None), time.monotonic(),
            )

        def on_disconnect(connection, userdata, flags, reason, properties):
            if flags.is_disconnect_packet_from_server or reason.is_failure:
                loop.call_soon_threadsafe(mark_disconnected, connection)

        def mark_disconnected(connection):
            if self.mqtt is connection:
                self.mqtt_disconnected = True

        self.mqtt.on_disconnect = on_disconnect
        self.mqtt.on_connect = on_connect
        self.mqtt.on_message = on_message
        connect(self.mqtt)

    async def set_command(self, value, now, force=False):
        if not force and value == self.command and now - self.command_sent < 1:
            return
        self.command = value
        if publish(self.mqtt, f"command/{SERVO}", str(value), expiry=2):
            self.command_sent = now
        if self.ready:
            await self.db.set(WATCH_KEY + "command", encode({
                "score": value, "source": "live", "received_ms": time.time_ns() // 1_000_000,
            }), ex=FRESH)

    async def invalidate(self, now):
        self.smooth = None
        await self.set_command(-1, now)

    async def raw(self, payload, at):
        while self.receipts and at - self.receipts[0] >= 1:
            self.receipts.popleft()
        if len(self.receipts) >= 10:
            self.count["rate_limited_batches"] += 1
            return
        self.receipts.append(at)
        try:
            data = raw_batch(payload)
        except (ValueError, UnicodeError, RecursionError):
            self.count["invalid_batches"] += 1
            return
        old = self.latest
        boot = data["boot_id"]
        if boot in self.retired_boots:
            self.count["late_batches"] += 1
            return
        if self.boot != boot:
            if self.boot is not None:
                retired = [*self.retired_boots, self.boot]
                await self.new_session()
                self.retired_boots.extend(retired)
            self.boot = boot
            old = None
        if old and (data["seq"] <= old["seq"] or data["first_sample"] <= old["first_sample"]):
            self.count["duplicate_batches" if data["seq"] == old["seq"] else "late_batches"] += 1
            return
        if old and data.get("synthetic", False) != old.get("synthetic", False):
            self.count["invalid_batches"] += 1
            return
        usable = all(data["valid"].values()) and data["temp_age_ms"] <= 1500
        missing = data["first_sample"] - old["first_sample"] - BATCH_SIZE if old else 0
        ordered = old and (
            data["seq"] == old["seq"] + 1
            and 150 <= data["t0_ms"] - old["t0_ms"] <= 350
            and at - self.latest_at < FRESH
            and data["dropped_samples"] - old["dropped_samples"] == missing
        )
        # Count only gaps inside the candidate window, excluding its leading edge.
        recent = list(self.buffer)[-(WINDOW_BATCHES - 1):]
        recent_missing = recent[-1]["first_sample"] - recent[0]["first_sample"] - (
            len(recent) - 1
        ) * BATCH_SIZE if recent else 0
        repair = bool(
            usable and recent and ordered and 0 < missing
            and recent_missing + missing <= MAX_INTERPOLATED_SAMPLES
        )
        gap = bool(old and not (ordered and (missing == 0 or repair)))
        if repair:
            self.count["interpolated_samples"] += missing
        if gap or not usable:
            self.count["gap_batches" if gap else "unusable_batches"] += 1
            self.buffer.clear()
            self.issued.clear()
            self.result = None
            await self.invalidate(at)
        data["received_ms"] = time.time_ns() // 1_000_000
        self.latest, self.latest_at = data, at
        if gap or repair:
            self.wave.append(None)
            self.trend.append([None, None])
        self.wave.extend(data["ir"] if data["valid"]["ppg"] else [None] * 25)
        self.trend.append([
            sum(data["gsr"]) / 25 if data["valid"]["gsr"] else None,
            data["temp_c"] if data["valid"]["temp"] and data["temp_age_ms"] <= 1500 else None,
        ])
        if usable:
            self.buffer.append(data)
        async with self.db.pipeline(transaction=True) as pipe:
            pipe.set(WATCH_KEY + "latest_raw", encode(data), ex=FRESH)
            if gap or not usable:
                pipe.delete(WATCH_KEY + "buffer", WATCH_KEY + "latest_result")
            if usable:
                pipe.rpush(WATCH_KEY + "buffer", encode(data))
                pipe.ltrim(WATCH_KEY + "buffer", -48, -1)
                pipe.expire(WATCH_KEY + "buffer", FRESH)
            await pipe.execute()
        self.count["accepted_batches"] += 1
        self.count["reported_dropped_samples"] = data["dropped_samples"]

    def schedule(self, now):
        if len(self.buffer) < WINDOW_BATCHES or now - self.last_job < 1 or now - self.latest_at >= FRESH:
            return
        batches = list(self.buffer)[-WINDOW_BATCHES:]
        version = self.model and self.model["version"]
        self.job_seq += 1
        job = {
            "v": 1, "device_id": WATCH, "boot_id": self.boot, "session_id": self.generation,
            "calibration_id": version, "model_version": version, "job_seq": self.job_seq,
            "window_end_seq": batches[-1]["seq"], "window_end_received_ms": batches[-1]["received_ms"],
            "sample_rate_hz": RATE, "sample_count": WINDOW_SAMPLES, "batches": batches,
        }
        payload = encode(job)
        self.last_job = now
        if len(payload) <= JOB_LIMIT and publish(self.mqtt, f"jobs/{WATCH}", payload, expiry=3):
            self.issued[self.job_seq] = (now, job["window_end_seq"], version)
            if len(self.issued) > 8:
                self.issued.popitem(last=False)
            self.count["jobs_issued"] += 1

    async def accept(self, payload, at):
        try:
            item = decode(payload, 8192)
            seq = item.get("job_seq")
            issued = self.issued.get(seq) if integer(seq) else None
            worker = item.get("worker_id")
            version = self.model and self.model["version"]
            if (
                not issued or worker not in WORKERS or seq <= self.last_result_id
                or time.monotonic() - issued[0] > FRESH or item.get("device_id") != WATCH
                or not integer(item.get("v"), 1, 1)
                or item.get("session_id") != self.generation or item.get("boot_id") != self.boot
                or item.get("calibration_id") != version or item.get("model_version") != version
                or not integer(item.get("window_end_seq"), issued[1], issued[1])
                or version != issued[2] or not result_valid(item)
            ):
                raise ValueError("stale, unissued or invalid result")
        except (ValueError, UnicodeError, RecursionError):
            self.count["rejected_results"] += 1
            return
        self.issued.pop(seq)
        self.result, self.result_at, self.last_result_id = item, at, seq
        self.count["accepted_results"] += 1
        self.count[f"{worker}_jobs"] += 1
        node = self.nodes.setdefault(worker, {})
        node.update(last_job=seq, processing_ms=item["processing_ms"])
        if self.cal_state == "collecting" and item["quality_ok"] and issued[0] >= self.cal_started:
            self.cal_features.append(item["features"])
        score = item["deviation_score"]
        if score is None:
            await self.invalidate(at)
        else:
            self.smooth = score if self.smooth is None else self.smooth + 0.35 * (score - self.smooth)
            value = int(self.smooth + 0.5)
            if self.command >= 0 and abs(value - self.command) < 3:
                value = self.command
            await self.set_command(value, at)
            self.last_display_score = (value, at, version, "synthetic" if self.latest and self.latest.get("synthetic") else "wearable")
        summary = item | {
            "command": self.command, "received_ms": time.time_ns() // 1_000_000,
            "source": "synthetic" if self.latest and self.latest.get("synthetic") else "wearable",
        }
        async with self.db.pipeline(transaction=True) as pipe:
            pipe.set(WATCH_KEY + "latest_result", encode(summary), ex=FRESH)
            pipe.rpush(WATCH_KEY + "history", encode(summary))
            pipe.ltrim(WATCH_KEY + "history", -3600, -1)
            await pipe.execute()

    async def status(self, device, payload, retained, expiry, at):
        if device not in (WATCH, SERVO, *WORKERS):
            return
        try:
            item = decode(payload, 1024)
            if item.get("device_id") != device or item.get("state") not in ("online", "offline"):
                return
            if retained and item["state"] == "online" and not expiry:
                return
            measured = item.get("measured_rate_hz")
        except (ValueError, UnicodeError, RecursionError):
            return
        self.last_status[device] = (at, item["state"], measured if number(measured, 0, 1000) else None)
        await self.db.set(f"node:{device}:heartbeat", encode(item), ex=FRESH)
        if device == WATCH and item["state"] == "offline":
            self.buffer.clear()
            self.issued.clear()
            self.result = None
            self.latest_at = 0
            await self.invalidate(at)
            await self.db.delete(WATCH_KEY + "buffer", WATCH_KEY + "latest_raw", WATCH_KEY + "latest_result")

    async def new_session(self, *, delete_history=False):
        await self.set_command(-1, time.monotonic(), force=True)
        self.reset_state()
        await self.clear_storage(history=delete_history)
        await self.activate_starter()
        self.count.clear()

    async def activate_starter(self):
        meta = STARTER["metadata"]
        await self.db.set(f"model:{WATCH}:{meta['version']}", encode(STARTER))
        self.model = meta
        self.cal_state = "pretrained"

    async def begin_calibration(self):
        self.cal_features = []
        self.cal_started = time.monotonic()
        self.cal_state = "collecting"
        self.cal_detail = None

    def enter_production(self):
        if self.cal_state in ("collecting", "training"):
            self.generation = uuid.uuid4().hex
            self.issued.clear()
            self.cal_features.clear()
            self.cal_started = None
            self.cal_detail = None
            self.cal_state = "trained" if self.model and self.model["kind"] == "adapted" else "pretrained"

    async def fit(self, generation, features):
        try:
            artifact = await asyncio.to_thread(adapt, features, STARTER)
        except Exception as error:
            async with self.lock:
                if self.generation == generation:
                    self.cal_state = "failed"
                    self.cal_detail = str(error)
            return
        async with self.lock:
            if self.generation != generation or not self.ready:
                return
            meta = artifact["metadata"]
            try:
                async with self.db.pipeline(transaction=True) as pipe:
                    pipe.set(f"model:{WATCH}:{meta['version']}", encode(artifact))
                    pipe.set(WATCH_KEY + "baseline", encode(meta))
                    await pipe.execute()
            except RedisError:
                self.recovery = True
                return
            previous = self.model
            self.model = meta
            self.issued.clear()
            self.result = None
            self.cal_state = "trained"
            await self.invalidate(time.monotonic())
            if previous and previous["kind"] == "adapted":
                try:
                    await self.db.delete(f"model:{WATCH}:{previous['version']}")
                except RedisError:
                    self.recovery = True

    async def tick(self, now):
        if self.cal_state == "collecting":
            if len(self.cal_features) >= ADAPT_WINDOWS:
                self.cal_state = "training"
                self.training = asyncio.create_task(self.fit(self.generation, self.cal_features.copy()))
            elif now - self.cal_started >= CAL_SECONDS:
                self.cal_state = "failed"
                self.cal_detail = f"Fewer than {ADAPT_WINDOWS} usable resting windows. Current model remains active."
        if not self.mqtt.is_connected() or now - self.latest_at >= FRESH or now - self.result_at >= FRESH:
            if now - self.latest_at >= FRESH:
                self.buffer.clear()
                self.issued.clear()
            if self.command != -1 or now - self.command_sent >= 1:
                await self.invalidate(now)
        if self.mqtt.is_connected():
            self.schedule(now)

    async def consume(self):
        next_metrics = 0
        while True:
            try:
                async with self.lock:
                    if self.mqtt_disconnected:
                        # Discard Paho's in-memory QoS 1 state so reconnect cannot
                        # retransmit a command issued before the disconnect.
                        self.mqtt.disconnect()
                        self.mqtt.loop_stop()
                        self.mqtt = client("admin")
                        self.mqtt_disconnected = False
                        self.start_mqtt()
                        self.issued.clear()
                        self.buffer.clear()
                        self.result = None
                        while not self.queue.empty():
                            self.queue.get_nowait()
                        await self.invalidate(time.monotonic())
                        await self.db.delete(WATCH_KEY + "buffer", WATCH_KEY + "latest_result")
                    if not self.ready or self.recovery:
                        self.ready = False
                        await self.set_command(-1, time.monotonic(), force=True)
                        while not self.queue.empty():
                            self.queue.get_nowait()
                        self.reset_state()
                        await self.clear_storage()
                        await self.activate_starter()
                        self.ready, self.recovery = True, False
                        self.count.clear()
                    for _ in range(min(self.queue.qsize(), 32)):
                        topic, payload, retained, expiry, at = self.queue.get_nowait()
                        if time.monotonic() - at > FRESH:
                            self.count["queue_drops"] += 1
                            continue
                        if topic == f"raw/{WATCH}" and not retained:
                            await self.raw(payload, at)
                        elif topic == f"results/{WATCH}" and not retained:
                            await self.accept(payload, at)
                        elif topic.startswith("status/"):
                            await self.status(topic.split("/")[1], payload, retained, expiry, at)
                        elif topic == f"ack/{SERVO}" and not retained:
                            self.read_ack(payload, at)
                    now = time.monotonic()
                    if self.mqtt_disconnected:
                        continue
                    await self.tick(now)
                    if now >= next_metrics and self.count:
                        await self.db.hset(METRICS, mapping=dict(self.count))
                        next_metrics = now + 1
            except RedisError as error:
                if self.ready:
                    LOG.warning("Valkey unavailable: %s", error)
                self.ready = False
                await self.set_command(-1, time.monotonic(), force=True)
                await asyncio.sleep(1)
            await asyncio.sleep(0.05)

    def read_ack(self, payload, at):
        try:
            ack = decode(payload, 1024)
            score = ack.get("score")
            if ack.get("device_id") == SERVO and integer(score, -1, 100) and integer(
                ack.get("angle"), 0 if score == -1 else (50 + 8 * score + 2) // 5,
                0 if score == -1 else (50 + 8 * score + 2) // 5,
            ):
                self.ack = ack | {"received_ms": time.time_ns() // 1_000_000}
                self.ack_at = at
        except (ValueError, UnicodeError, RecursionError):
            self.count["invalid_ack"] += 1

    def snapshot(self):
        now = time.monotonic()
        active = self.ready and self.mqtt.is_connected()
        raw = self.latest if active and now - self.latest_at < FRESH else None
        result = self.result if raw and now - self.result_at < FRESH else None
        nodes = {}
        for device in (WATCH, SERVO, *WORKERS):
            at, status, sample_rate = self.last_status.get(device, (0, "unknown", None))
            if status == "online" and (not active or now - at >= FRESH):
                status = "stale"
            nodes[device] = self.nodes.get(device, {}) | {
                "state": "online" if device == WATCH and raw else status,
                "jobs": self.count.get(f"{device}_jobs", 0),
                "measured_rate_hz": sample_rate if raw and now - at < FRESH else None,
            }
        display = None
        if self.last_display_score is not None:
            value, at, version, score_source = self.last_display_score
            display = {
                "value": value, "age_seconds": max(0, int(now - at)),
                "fresh": bool(result and self.command >= 0 and result["model_version"] == version),
                "source": score_source, "model_version": version,
            }
        return {
            "mode": "training" if self.cal_state in ("collecting", "training") else "production",
            "display_score": display,
            "nodes": nodes, "metrics": dict(self.count),
            "source": ("synthetic" if raw.get("synthetic") else "wearable") if raw else None,
            "wave": list(self.wave) if raw else [], "trend": list(self.trend) if raw else [],
            "latest_raw": raw, "result": result, "window_batches": min(len(self.buffer), WINDOW_BATCHES),
            "window_target_batches": WINDOW_BATCHES,
            "command": self.command if result else -1,
            "ack": self.ack if active and self.ack and now - self.ack_at < FRESH else None,
            "calibration": {"state": self.cal_state, "samples": len(self.cal_features), "target": ADAPT_WINDOWS,
                            "seconds_left": max(0, int(CAL_SECONDS - (now - self.cal_started)))
                            if self.cal_state == "collecting" else None,
                            "model": self.model, "detail": self.cal_detail},
        }


@asynccontextmanager
async def lifespan(app):
    service = Coordinator()
    app.state.service = service
    service.start_mqtt()
    task = asyncio.create_task(service.consume())
    try:
        yield
    finally:
        task.cancel()
        if getattr(service, "training", None):
            service.training.cancel()
        with suppress(asyncio.CancelledError):
            await task
        with suppress(RedisError):
            await service.set_command(-1, time.monotonic(), force=True)
        service.mqtt.disconnect()
        service.mqtt.loop_stop()
        await service.db.aclose()


app = FastAPI(lifespan=lifespan)
STATIC = Path(__file__).with_name("static")
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
async def index():
    return FileResponse(STATIC / "index.html")


@app.get("/health")
async def health():
    service = app.state.service
    try:
        valkey = service.ready and await asyncio.wait_for(service.db.ping(), 0.5)
    except (RedisError, TimeoutError):
        valkey = False
    mqtt = service.mqtt.is_connected()
    return JSONResponse({"ok": valkey and mqtt, "mqtt": mqtt, "valkey": valkey},
                        status_code=200 if valkey and mqtt else 503)


@app.get("/api/history")
async def history(start: int, end: int, view: str = "live"):
    if not integer(start) or not integer(end) or not 0 < end - start <= 86_400_000:
        return JSONResponse({"detail": "Choose a time range up to 24 hours."}, status_code=400)
    try:
        if view != "live":
            return JSONResponse({"detail": "Unknown timeline view."}, status_code=400)
        entries = await app.state.service.db.lrange(WATCH_KEY + "history", 0, -1)
    except RedisError:
        return JSONResponse({"detail": "Score history is temporarily unavailable."}, status_code=503)
    return summarize(entries, start, end)


@app.get("/api/state")
async def state():
    return app.state.service.snapshot()


def same_origin(connection):
    origin = connection.headers.get("origin")
    scheme = {"ws": "http", "wss": "https"}.get(connection.url.scheme, connection.url.scheme)
    return origin is None or origin == f"{scheme}://{connection.url.netloc}"


@app.post("/api/calibrate/watch-01")
async def calibrate(request: Request):
    if not same_origin(request):
        return JSONResponse({"detail": "Origin does not match the dashboard"}, status_code=403)
    service = app.state.service
    async with service.lock:
        if not service.ready or not service.latest or time.monotonic() - service.latest_at >= FRESH:
            return JSONResponse({"detail": "Connect a fresh watch or synthetic stream first"}, status_code=409)
        if service.cal_state in ("collecting", "training"):
            return JSONResponse({"detail": "Calibration already running"}, status_code=409)
        await service.begin_calibration()
    return service.snapshot()


@app.post("/api/production/watch-01")
async def production(request: Request):
    if not same_origin(request):
        return JSONResponse({"detail": "Origin does not match the dashboard"}, status_code=403)
    service = app.state.service
    async with service.lock:
        service.enter_production()
    return service.snapshot()


@app.post("/api/reset/watch-01")
async def reset(request: Request):
    if not same_origin(request):
        return JSONResponse({"detail": "Origin does not match the dashboard"}, status_code=403)
    service = app.state.service
    async with service.lock:
        await service.new_session(delete_history=True)
    return service.snapshot()


@app.websocket("/ws/dashboard")
async def dashboard(socket: WebSocket):
    if not same_origin(socket):
        await socket.close(code=1008)
        return
    await socket.accept()
    try:
        while True:
            await socket.send_json(app.state.service.snapshot())
            try:
                if (await asyncio.wait_for(socket.receive(), 0.25))["type"] == "websocket.disconnect":
                    return
            except TimeoutError:
                pass
    except (WebSocketDisconnect, RuntimeError, OSError):
        return
