"""MQTT v1 wire contracts and shared connection settings."""
import json
import math
import os
import re

import paho.mqtt.client as mqtt
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.properties import Properties

PREFIX = "physioguard/"
WATCH = "watch-01"
SERVO = "servo-01"
WORKERS = ("worker-01", "worker-02")
BATCH_SIZE = 25
RATE = 100
WINDOW_BATCHES = 5
WINDOW_SAMPLES = WINDOW_BATCHES * BATCH_SIZE
MAX_INTERPOLATED_SAMPLES = 2
JOB_LIMIT = 128 * 1024
WATCH_KEY = f"watch:{WATCH}:"


def encode(value):
    return json.dumps(value, separators=(",", ":"), allow_nan=False)


def number(value, low, high):
    return type(value) in (float, int) and low <= value <= high and math.isfinite(value)


def integer(value, low=0, high=2**53 - 1):
    return type(value) is int and low <= value <= high


def finite_json_number(token):
    value = float(token)
    if not math.isfinite(value):
        raise ValueError("nonfinite JSON number")
    return value


def decode(payload, limit):
    if len(payload) > limit:
        raise ValueError("payload too large")
    data = json.loads(payload, parse_float=finite_json_number, parse_constant=finite_json_number)
    if not isinstance(data, dict):
        raise ValueError("expected object")
    return data


def raw_batch(payload):
    data = decode(payload, 4096)
    if type(data.get("v")) is not int or data["v"] != 1 or data.get("device_id") != WATCH:
        raise ValueError("identity")
    if not isinstance(data.get("boot_id"), str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", data["boot_id"]):
        raise ValueError("boot ID")
    for field in ("seq", "first_sample", "t0_ms", "temp_seq", "temp_age_ms", "dropped_samples"):
        if not integer(data.get(field)):
            raise ValueError(field)
    if not integer(data.get("sample_rate_hz"), RATE, RATE):
        raise ValueError("sample rate")
    for field, maximum in (("ir", 262143), ("red", 262143), ("gsr", 4095)):
        samples = data.get(field)
        if not isinstance(samples, list) or len(samples) != BATCH_SIZE or not all(
            integer(sample, 0, maximum) for sample in samples
        ):
            raise ValueError(field)
    flags = data.get("valid")
    if not isinstance(flags, dict) or set(flags) != {"ppg", "gsr", "temp"} or any(
        type(value) is not bool for value in flags.values()
    ):
        raise ValueError("valid flags")
    if not number(data.get("temp_c"), -70, 380) and not (data.get("temp_c") is None and not flags["temp"]):
        raise ValueError("temperature")
    if type(data.get("synthetic", False)) is not bool:
        raise ValueError("source")
    return data


def result_valid(result):
    flags = result.get("quality_flags")
    features = result.get("features")
    score = result.get("deviation_score")
    quality = result.get("quality_ok")
    if type(quality) is not bool or not isinstance(flags, list) or len(flags) > 12 or not all(
        isinstance(flag, str) and 0 < len(flag) <= 80 for flag in flags
    ):
        return False
    if not all(number(result.get(field), 0, maximum) for field, maximum in (
        ("quality_score", 1), ("processing_ms", 3000)
    )):
        return False
    if quality:
        if not isinstance(features, list) or len(features) != 6 or not all(
            number(value, -1, 1) for value in features
        ):
            return False
    elif features is not None or score is not None:
        return False
    timing = result.get("inference_ms")
    return (timing is None if score is None else
            bool(result.get("model_version")) and integer(score, 0, 100) and number(timing, 0, 3000))


def client(client_id, username=None, password=None):
    connection = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id, protocol=mqtt.MQTTv5)
    connection.username_pw_set(username or client_id, password if password is not None else os.environ["MQTT_PASSWORD"])
    connection.reconnect_delay_set(1, 5)
    connection.max_queued_messages_set(12)
    return connection


def connect(connection, host=None):
    port = int(os.getenv("MQTT_PORT", "1883"))
    connection.connect_async(host or os.getenv("MQTT_HOST", "mosquitto"), port, 10, clean_start=True)
    connection.loop_start()


def publish(connection, path, payload, qos=1, expiry=None, retain=False):
    if not connection.is_connected():
        return False
    properties = None
    if expiry:
        properties = Properties(PacketTypes.PUBLISH)
        properties.MessageExpiryInterval = expiry
    info = connection.publish(PREFIX + path, payload, qos=qos, retain=retain, properties=properties)
    return info.rc == mqtt.MQTT_ERR_SUCCESS
