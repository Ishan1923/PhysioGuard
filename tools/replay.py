"""Explicitly synthetic telemetry. Disconnect the physical watch before replay."""
import argparse
import math
import os
import random
import threading
import time
import uuid

from common.contracts import PREFIX, WATCH, client, connect, encode, publish


def batch(boot, seq, bad=False):
    first = 25 * seq
    rng = random.Random(seq)
    times = [index / 100 for index in range(first, first + 25)]
    wave = [math.sin(2 * math.pi * (1.15 * t + 0.1 * math.sin(t / 4))) for t in times]
    temp_seq = seq // 2
    return {
        "v": 1, "device_id": WATCH, "boot_id": boot, "seq": seq,
        "first_sample": first, "t0_ms": first * 10, "sample_rate_hz": 100,
        "ir": [int(32000 + 650 * value + rng.gauss(0, 10)) if not bad else 0 for value in wave],
        "red": [int(21000 + 400 * value) if not bad else 0 for value in wave],
        "gsr": [int(1850 + 20 * math.sin(t / 11) + rng.gauss(0, 2)) for t in times],
        "temp_c": round(33.4 + 0.12 * math.sin(temp_seq / 27), 3),
        "temp_seq": temp_seq, "temp_age_ms": (seq % 2) * 250,
        "valid": {"ppg": not bad, "gsr": True, "temp": True},
        "dropped_samples": 0, "synthetic": True,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--seconds", type=int)
    parser.add_argument("--bad-contact-after", type=float)
    parser.add_argument("--commands", action="store_true")
    args = parser.parse_args()
    conn = client("synthetic-watch-01", "replay", os.environ["REPLAY_PASSWORD"])
    state = {"device_id": WATCH, "synthetic": True}
    status = f"status/{WATCH}"
    conn.will_set(PREFIX + status, encode(state | {"state": "offline"}), 1, True)
    ready = threading.Event()

    def on_connect(connection, userdata, flags, reason, properties):
        if reason.is_failure:
            print(f"Replay connection refused: {reason}", flush=True)
            return
        if args.commands:
            connection.subscribe(PREFIX + "command/servo-01", 1)
        ready.set()

    conn.on_connect = on_connect
    conn.on_message = lambda connection, userdata, message: print("COMMAND", message.payload.decode(), flush=True)
    connect(conn, args.host)
    try:
        if not ready.wait(8):
            raise SystemExit("MQTT broker unavailable or credentials rejected")
        print("SYNTHETIC TELEMETRY | watch-01", flush=True)
        boot = uuid.uuid4().hex[:12]
        start = time.monotonic()
        seq = 0
        while args.seconds is None or seq < args.seconds * 4:
            if seq % 4 == 0:
                publish(conn, status, encode(state | {"state": "online", "measured_rate_hz": 100}), qos=0, retain=True)
            bad = args.bad_contact_after is not None and seq >= args.bad_contact_after * 4
            publish(conn, f"raw/{WATCH}", encode(batch(boot, seq, bad)), qos=0)
            seq += 1
            time.sleep(max(0, start + seq / 4 - time.monotonic()))
    except KeyboardInterrupt:
        pass
    finally:
        if conn.is_connected():
            conn.publish(PREFIX + status, encode(state | {"state": "offline"}), qos=1, retain=True).wait_for_publish(2)
        conn.disconnect()
        conn.loop_stop()


if __name__ == "__main__":
    main()
