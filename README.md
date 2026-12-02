# PhysioGuard

**Distributed MQTT-based wearable physiological monitoring, edge inference and physical actuation**

> This README is the technical specification. See [Run the MVP](#18-run-the-mvp) for startup, verification, and firmware setup. The score is a personalized physiological deviation index for demonstration purposes.

## 1. Objective

Build a small, reproducible IoT demonstration using an existing ESP32 wearable and a remote ESP8266-driven servo or LED. The wearable measures PPG, skin temperature and GSR. A local cluster processes complete sensor windows using a lightweight neural network, validates the results and publishes an integer command to the actuator. A FastAPI website shows live signals, model output, data quality and worker status.

The demonstration should make two engineering contributions visible: physiological sensor fusion with unreliable-data rejection, and inference-worker failover without disconnecting the wearable from the messaging broker.

## 2. Scope and architecture

```mermaid
flowchart TD
    W[ESP32 wearable] -->|MQTT raw batches| B[Mosquitto broker]
    B -->|raw telemetry| A[FastAPI admin / coordinator]
    A <-->|buffers, calibration, results, metrics| V[(Valkey)]
    A -->|complete inference jobs via MQTT| B
    B -->|shared subscription| N1[Inference worker 1]
    B -->|shared subscription| N2[Inference worker 2]
    N1 -->|results| B
    N2 -->|results| B
    B -->|results| A
    A -->|validated integer command| B
    B -->|MQTT command| E[ESP8266 actuator]
    E --> S[SG90 servo / LEDs]
    E -->|status and applied command| B
    A -->|WebSocket snapshots| D[Browser dashboard]
```

Run five containers on one laptop: Mosquitto, Valkey, FastAPI admin, and two identical Python inference workers. The two workers are independent processes but not independent physical machines. MQTT is the only device messaging protocol. WebSocket connects the browser to FastAPI; HTTP serves the website and calibration controls. No separate NGINX, Kubernetes, SQL database, Kafka, cloud provider, or consistent hashing is needed. The broker distributes complete jobs among equivalent stateless workers, so affinity would add complexity without benefit.

The admin service is the coordinator and command authority; it alone publishes actuator commands. The workers never control the actuator directly. Broker, Valkey, admin and laptop remain single points of failure. The MVP demonstrates inference-worker redundancy, not complete high availability.

## 3. Hardware and wiring

The hardware specification below includes the original servo option. The current actuator sketch drives an eight-LED bar. See Section 18 for its pin mappings.

### Wearable: ESP32 DevKit

Preserve the existing soldered hardware; verify pin mappings and module supply ratings before flashing.

| Sensor | Interface | ESP32 pins | Output |
| --- | --- | --- | --- |
| MAX30102 | I2C, address 0x57 | SDA 21, SCL 22 | Raw IR and red PPG counts |
| MLX90614 | I2C, normally 0x5A | SDA 21, SCL 22 | Object temperature, degrees Celsius |
| CJMCU-6701 GSR | SPI | CS 5, SCK 18, MISO 19 | Raw ADC counts |

Use a shared 100 kHz I2C bus. Initialize and scan the bus, report detected devices, and continue reporting missing-sensor flags instead of inventing readings. Configure MAX30102 for 400 samples/s with 4-sample averaging as a starting point; verify effective FIFO output is approximately 100 Hz. Drain FIFO frequently. Adjust LED current and contact thresholds empirically, particularly for wrist contact. A fingertip is a fallback if wrist PPG is unreliable.

GSR: previous firmware assumed a 12-bit MCP3201-compatible SPI ADC with `SPI_MODE0`, 1 MHz clock, `(word >> 1) & 0x0FFF`. Confirm chip marking, bit alignment and voltage against the actual module before using this conversion. Do not report microsiemens without resistor calibration or assume the sign of conductance changes. Use raw counts. Temperature is skin surface/object temperature, not core body temperature.

### Actuator: ESP8266 (NodeMCU-style board assumed)

| Component | Suggested connection |
| --- | --- |
| SG90 servo signal | D5 / GPIO14 |
| Servo supply | Separate regulated 5 V supply adequate for servo current |
| Servo ground | Supply ground joined to ESP8266 ground |
| Optional status LED | D6 / GPIO12 through 220–330 ohm resistor |

Verify board silk-screen mapping. Do not power servo from the ESP8266 3.3 V pin. Use a lightweight paper pointer and cardboard gauge, limit mechanical travel, avoid loading or stalling the servo. If servo power is unavailable, use one LED with PWM intensity for valid scores and a distinct blink pattern for unavailable data.

Wearable safety: insulate exposed conductors, ensure mechanically stable optical contact, and verify the GSR electrode circuit is current-limited and appropriate for skin contact. Use battery power only while electrodes are attached; disconnect USB and chargers. Do bench diagnostics without attached electrodes. This is not a medical device.

## 4. Technology stack and local deployment

| Layer | Choice |
| --- | --- |
| Firmware | Arduino C++ (ESP32 / ESP8266 cores), PubSubClient, ArduinoJson, SparkFun MAX3010x, Adafruit MLX90614, SPI/Wire, ESP8266 Servo |
| Broker | Eclipse Mosquitto 2.x, MQTT 3.1.1 for MCU clients and MQTT 5 for Python workers/coordinator |
| Worker | Python 3.12, paho-mqtt 2.x, NumPy, SciPy, scikit-learn, joblib |
| Coordinator | FastAPI, Uvicorn, paho-mqtt 2.x, redis-py (Valkey-compatible) |
| Database | Valkey, bounded lists and expiring keys, AOF persistence |
| Frontend | Local HTML/CSS/JS, Canvas or SVG charts, WebSocket |
| Orchestration | Docker Compose; identical image for worker replicas |

Use official multi-architecture images compatible with Apple Silicon; pin tested image and dependency versions when implementation is complete. Serve all frontend assets locally (no CDN required). Start with one Wi-Fi hotspot or LAN that permits peer-to-peer connections. The laptop exposes only TCP 1883 (MQTT) and 8000 (dashboard). Use the laptop’s reachable local hostname in both firmware sketches, or use a reserved LAN IP. The firmware runs on the boards, so use the Mac’s hostname rather than loopback. A LAN endpoint provides the required single cluster ingress abstraction; a public IP is not necessary. Use MQTT usernames/passwords and topic ACLs; never publish physiological data to a public unauthenticated broker. Private LAN plaintext MQTT is a demo-only compromise; public deployments require TLS, proper authorization and protected storage. Keep Wi-Fi and MQTT secrets outside Git.

Startup overview (see [Run the MVP](#18-run-the-mvp) for credentials and replay):

```bash
test -f .env || cp .env.example .env
# Set each password in .env. The container generates the broker password file.
docker compose up --build -d
docker compose ps
docker compose logs -f admin worker1 worker2
```

Open `http://localhost:8000` on the laptop. Confirm port 1883 is reachable from the same network before flashing MCU firmware. Valkey port 6379 stays internal to Compose.

## 5. MQTT contracts

Prefix: `physioguard/`. IDs are `watch-01`, `servo-01`, `worker-01`, `worker-02`. All clients use distinct MQTT client IDs. Worker and admin sessions are clean/no offline backlog. Reconnect automatically and resubscribe. Do not retain raw telemetry, jobs, results or commands.

| Topic | Publisher | Subscriber | Publish QoS | Retained |
| --- | --- | --- | ---: | --- |
| `physioguard/raw/watch-01` | Wearable | Admin | 0 | No |
| `physioguard/jobs/watch-01` | Admin | Shared worker group | 1 | No |
| `physioguard/results/watch-01` | Worker | Admin | 1 | No |
| `physioguard/command/servo-01` | Admin | Actuator | 1 | No |
| `physioguard/status/watch-01` | Wearable | Admin | 0 | Yes |
| `physioguard/status/servo-01` | Actuator | Admin | 0 | Yes |
| `physioguard/status/worker-01` / `worker-02` | Workers | Admin | 1 | Yes |
| `physioguard/ack/servo-01` | Actuator | Admin | 0 | No |

Both workers subscribe at QoS 1 to `$share/inference-workers/physioguard/jobs/+` using MQTT 5. The broker selects one group member per matching delivery; the distribution need not be strictly round-robin. The admin subscribes to raw, results, status and ack topics, not the shared jobs subscription. Set Last Will (`offline`, retained, QoS 1) on device and worker status topics and publish `online` on successful connection. Also use periodic heartbeats/freshness; retained status can become stale. PubSubClient publishes QoS 0 only but can subscribe at QoS 1; this is intentional. Set its wearable buffer to at least 4096 bytes and check publish success.

## 6. Acquisition and raw telemetry

| Signal or operation | Target rate |
| --- | --- |
| PPG raw IR/red | 100 Hz effective |
| GSR | 100 Hz transmitted; optional oversampling/filtering if reliable |
| MLX90614 | Poll 2–4 Hz, repeat last measurement with age/sequence metadata |
| MQTT batches | 4/s (25 aligned samples each) |
| Inference jobs | 1/s, using a 1.25-second rolling window |
| Actuator commands | 1/s while valid; immediately invalidate on known loss |
| Dashboard | 4 Hz telemetry, 1 Hz inference/status snapshots |

Prefer a sampling task and a separate network task on ESP32, with a bounded queue. Do not block sampling on Wi-Fi or MQTT reconnect. Sample GSR alongside PPG output or timestamp its readings and explicitly align them; do not fabricate missing samples. Use sample counters and device monotonic timestamps (not wall-clock time). Queue overflow is recorded and drops oldest data instead of exhausting memory. Report sensor validity, measured sample rates, publish failures and dropped samples. Use 64-bit monotonic time or explicitly handle wraparound. Start with sensor acquisition working over Serial before enabling MQTT.

Example raw payload (shortened arrays for readability; real batches contain 25 samples each):

```json
{
  "v": 1,
  "device_id": "watch-01",
  "boot_id": "9c3d2a81",
  "seq": 1042,
  "first_sample": 26050,
  "t0_ms": 260500,
  "sample_rate_hz": 100,
  "ir": [28432, 28451, 28520],
  "red": [18231, 18245, 18278],
  "gsr": [1842, 1845, 1846],
  "temp_c": 33.42,
  "temp_seq": 520,
  "temp_age_ms": 120,
  "valid": {"ppg": true, "gsr": true, "temp": true},
  "dropped_samples": 0
}
```

Validate topic/device identity, schema version, array lengths, numeric ranges, finite values, payload size and expected sample rate. `boot_id` is a new random value on every device boot. Track gaps and duplicates using `(device_id, boot_id, seq)` and sample counters; do not join windows across restarts or missing samples as if continuous. Server receipt time is the authoritative freshness clock; the device clock describes sampling intervals.

## 7. Coordinator and job scheduling

1. Receive and validate telemetry, enforce a per-device limit of 10 batches/s and a maximum raw payload of 4096 bytes. Count malformed, duplicate and rate-limited messages.
2. Append accepted batches to a bounded rolling buffer. Preserve the latest raw values and server receipt timestamps in Valkey. Reject late/duplicate messages for the live stream.
3. Once a contiguous, sufficiently complete 1.25-second window is available, build a self-contained job at most once per second. Include timestamps/sample indices, raw samples, calibration/model version and a unique increasing `job_seq`. A window may bridge up to two explicitly indexed missing samples (20 ms total at 100 Hz) between consecutive valid batches. Workers linearly interpolate IR and GSR between real readings and label the result. Larger gaps, missing batches, and invalid readings clear the window. Live charts show the original gaps.
4. Publish the job to MQTT at QoS 1, with a bounded payload (e.g. 128 KiB). For MQTT 5 set short message expiry (3 seconds). No unbounded backlog or indefinite retries; new windows supersede missed jobs.
5. Accept a result only if its session, calibration version, job ID and worker identity match an issued job; its age is at most 3 seconds; its job sequence is newer than the latest accepted result; and its values are valid. Duplicate or late results must not rewind the servo. Keep only a small bounded set of issued jobs.
6. Store result and metrics, publish the current validated command and update the dashboard. If any required reading is missing, expired or invalid, issue `-1` rather than a high or low score.

Illustrative job envelope (signal arrays omitted here, not in the actual job):

```json
{
  "v": 1,
  "device_id": "watch-01",
  "boot_id": "9c3d2a81",
  "calibration_id": "cal-01",
  "job_seq": 87,
  "window_end_seq": 1042,
  "window_end_received_ms": 1796145600000,
  "sample_rate_hz": 100,
  "sample_count": 125,
  "model_version": "cal-01"
}
```

Jobs contain all required samples and a calibration version. Workers fetch immutable calibration/model data by that version from Valkey and may cache it locally. Jobs do not depend on prior jobs being assigned to the same worker. Keep callbacks short; use a bounded queue/executor for processing and hand data to FastAPI's event loop safely. Do not run multiple admin replicas in the MVP.

## 8. Signal processing and neural network

### 8.1 Quality gate (before neural inference)

Start with deterministic, interpretable validity checks: contact/DC level (empirically calibrated), non-clipped PPG, adequate pulsatile amplitude, reasonable peak spacing, sufficient number of plausible peaks, complete sample window, fresh temperature and valid GSR ADC values. Filter PPG using a configurable bandpass (e.g. 0.5–4 Hz, SciPy SOS filter), detect peaks with minimum spacing/prominence, and estimate BPM from median beat intervals. Reject unusable intervals rather than inventing a BPM. Motion artifacts can evade these checks; do not claim reliable artifact classification without labelled tests. Apply equivalent basic range/freshness checks to GSR and temperature. Expose quality flags and a heuristic quality index separately from the model score.

### 8.2 Personalized neural anomaly detection

Use a small MLP autoencoder: **6 → 8 → 3 → 8 → 6**, implemented via `MLPRegressor(hidden_layer_sizes=(8, 3, 8))` or equivalent. Train to reconstruct standardized resting-state feature vectors (`fit(X, X)`). The model estimates physiological deviation, not the cause of that deviation.

Each 1.25-second window covers five batches (125 samples). The short-window model uses two dimensionless shape features (relative change and normalized variation) per sensor, in the order optical PPG, GSR/EDA, and temperature. Pulse rate and beat interval variation are omitted because the window is too short to estimate them reliably. Raw sensor range and contact checks remain in force.

The backend starts with a pretrained 6 → 8 → 3 → 8 → 6 autoencoder. It can score complete, valid windows immediately. Start resting calibration to collect 12 valid watch windows, with up to 75 seconds to collect them. During collection the current model continues to score. Adaptation updates the pretrained output layer with regularization toward its original weights, then recalculates the reconstruction threshold from the user's resting windows. A failed attempt leaves the current model active. A restart, watch reboot or clear session restores the public-data starter.

The starter was trained on 222 windows from the initial resting segments of stress sessions S01 and S12 using Hongn et al., *Wearable Device Dataset from Induced Stress and Structured Exercise Sessions*, PhysioNet v1.0.1, DOI [10.13026/he0v-tf17](https://doi.org/10.13026/he0v-tf17), Open Data Commons Attribution License v1.0. The published recordings use an Empatica E4. Device transfer and clinical performance remain unvalidated. To reproduce the starter, download the BVP, EDA, TEMP and tags CSVs for both subjects into local folders, then run `python -m tools.pretrain admin/starter_model.json path/to/S01 path/to/S12`.

Reconstruction error is mapped from the resting 95th percentile to 0–100 with a scale floor, clamped, and smoothed with an EMA and a small deadband. The dashboard identifies the model as dataset-pretrained or watch-adapted. The score is an engineering visualization of deviation from rest.

### 8.3 Worker response

```json
{
  "v": 1,
  "device_id": "watch-01",
  "boot_id": "9c3d2a81",
  "calibration_id": "cal-01",
  "job_seq": 87,
  "window_end_seq": 1042,
  "worker_id": "worker-02",
  "quality_ok": true,
  "quality_score": 0.94,
  "quality_flags": [],
  "features": [76.0, 25.0, 1842.0, 3.0, 33.42, 0.01],
  "deviation_score": 42,
  "inference_ms": 2.1,
  "processing_ms": 11.8,
  "model_version": "cal-01"
}
```

All numbers are illustrative, not measured. On invalid signals, use null for unavailable features/score, `quality_ok` as appropriate and explicit flags. Inference timing measures model prediction only; processing time includes feature extraction. Avoid claims about total network latency based solely on device timestamps.

## 9. Valkey storage contract

Use a single free, locally hosted Valkey instance (no cloud quota or billing). Enable AOF and mount a named Docker volume. Keep the database internal. All keys below are examples for watch-01; namespace by device/session and bound history. Use atomic pipelines/transactions for append + trim + TTL operations.

| Key | Type / contents | Retention |
| --- | --- | --- |
| `watch:watch-01:latest_raw` | JSON string | 3 s TTL |
| `watch:watch-01:buffer` | List of raw batches | max 48 batches; expire after inactivity |
| `watch:watch-01:baseline` | JSON calibration metadata/version | Session |
| `model:watch-01:cal-01` | Trusted serialized model and scaler | Session, bound old versions |
| `watch:watch-01:latest_result` | JSON result | 3 s TTL |
| `watch:watch-01:history` | List of result summaries | max 3600 entries |
| `watch:watch-01:command` | Integer plus server timestamp metadata | 3 s TTL |
| `node:worker-01:heartbeat` etc. | JSON | 3 s TTL |
| `metrics:session` | Hash of counters | Session |

Clear ephemeral buffers, current command, active session and calibration state on coordinator restart (or explicitly resume only after verified fresh data and calibration). AOF durability must not cause stale data to drive the servo. History and current state are separate. Avoid unbounded raw recording; use CSV export only if time permits. Obtain participant consent, store only demonstration data, and provide a reset/delete option.

## 10. Actuator command contract

Topic `physioguard/command/servo-01`, payload ASCII integer only, QoS 1, non-retained. Example: `42`.

| Value | Meaning |
| --- | --- |
| `-1` | Unavailable / calibrating / stale / invalid signal |
| `0–32` | Low deviation from resting baseline |
| `33–65` | Moderate deviation |
| `66–100` | High deviation |

For valid values map to `angle = round(10 + 1.6 * score)`, giving 10–170 degrees. At score 42 the angle is 77 degrees. Position 0 degrees is reserved for unavailable; label it explicitly on the gauge. Verify mechanical limits. Optional LED: indicate valid state with steady brightness proportional to score, unavailable with a slow blink. Do not interpret unavailable as low stress.

ESP8266 must start unavailable, subscribe at QoS 1, parse exactly one bounded integer, ignore malformed values and apply an independent 3-second command watchdog (immediate unavailable on known MQTT disconnect). Use nonblocking timing and no indefinite reconnect loops. Duplicate valid commands are idempotent. Use MQTT 5 message expiry of 2 seconds on command publication where supported by the broker; the MCU uses a clean MQTT 3.1.1 session, commands are never retained, and command backlog must be avoided. A bare integer cannot prove freshness or order independently; for a production design use a versioned timestamped envelope, authenticated commands and replay protection. Publish an optional applied-command acknowledgement containing device ID, score and angle for dashboard observability.

## 11. Worked example (entire end-to-end flow)

All values in this example are hypothetical; they are not predetermined demo outputs.

1. Watch connects to broker at `192.168.1.10:1883` (example IP). It announces online status and streams 25-sample batches at 4 Hz, e.g. raw batch 1042.
2. Admin validates and appends batch 1042 to Valkey. The 1.25-second contiguous rolling window now contains 125 samples (five batches of 25 samples).
3. Admin sends job 87 with a complete window and `cal-01` model version to `physioguard/jobs/watch-01`.
4. Mosquitto routes job 87 to worker-02 in the shared subscriber group. Worker extracts features, checks quality, loads the versioned model and returns score 42 with quality OK.
5. Admin verifies session, calibration ID, job order, freshness and ranges. Assume the smoothed final score is also 42. It writes result/history and publishes ASCII `42` to `physioguard/command/servo-01`.
6. ESP8266 receives 42, maps it to 77 degrees and moves the physical pointer. It reports the applied angle. FastAPI pushes a dashboard snapshot showing worker-02, raw sensor values, quality and command.
7. Kill worker-02. The wearable stays connected to Mosquitto. After the broker notices disconnection, new complete jobs go to worker-01; it uses the same calibration. An in-flight job may be lost, but the next window can be processed. If results become stale, the gauge first moves to unavailable rather than pretending it has fresh data.
8. Lift the watch from skin. PPG quality fails; the admin sends `-1`. Reattach it, wait for a complete valid window, and the gauge resumes with fresh inference. No emotional stimulus is required for this fault-handling demonstration.

## 12. Dashboard and API

Serve local, responsive dark or light interface with strong contrast and large typography suitable for a projector. Prioritize a clear live demo over a large settings panel.

- Top row: watch/actuator connectivity, calibration state, measured sample rate, active worker.
- Live PPG waveform (IR), GSR ADC trend and skin temperature trend; display missing measurements as unavailable.
- Main panel: large analog-style deviation gauge matching the servo; show signal quality separately and explicit rejection reasons.
- Cluster panel: worker-01/02 status, jobs processed, last job ID, processing latency, dropped/late/invalid batches, accepted/rejected results and last actuator acknowledgement.
- Controls: start/reset calibration, clear session, optional CSV export. Clearly distinguish real telemetry, synthetic replay and heuristic fallback. Never silently inject simulated data into live mode.

| Route | Purpose |
| --- | --- |
| `GET /` | Dashboard HTML |
| `GET /health` | Admin and dependencies status |
| `GET /api/state` | Current snapshot |
| `POST /api/calibrate/watch-01` | Begin baseline collection |
| `POST /api/reset/watch-01` | Clear session; immediately invalidate command |
| `WS /ws/dashboard` | Snapshot updates; reconnect on loss |

The dashboard should remain responsive even if no MCU or worker is connected. Avoid exposing container-control endpoints to the web; use the local terminal for failover experiments.

## 13. Proposed repository layout

```text
physioguard/
├── README.md
├── compose.yaml
├── .env.example
├── .gitignore
├── mosquitto/
│   ├── mosquitto.conf
│   └── acl.example
├── common/
│   ├── contracts.py
│   └── features.py
├── admin/
│   ├── Dockerfile
│   ├── requirements.txt
│   ├── main.py
│   └── static/
│       ├── index.html
│       ├── app.js
│       └── style.css
├── worker/
│   ├── Dockerfile
│   ├── requirements.txt
│   ├── main.py
│   └── model.py
├── firmware/
│   ├── watch/watch.ino
│   └── actuator/actuator.ino
├── tools/
│   └── replay.py
└── tests/
    ├── test_contracts.py
    ├── test_quality.py
    └── test_decisions.py
```

One common backend build context can copy shared modules into both service images. Two workers use the same worker image with different `WORKER_ID` environment variables. Use service names `mosquitto`, `valkey`, `admin`, `worker1`, `worker2` in Compose. Configure restart policy and reconnection for transient dependency loss. Do not embed hardware secrets in source.

## 14. Implementation order and time budget

Target: 60 minutes, aggressive and contingent on available libraries, working hardware and Docker image downloads. Backend and firmware can be implemented in parallel by teammates. Prefer a functioning vertical slice over all optional metrics.

| Order | Task | Target |
| --- | --- | ---: |
| 1 | Compose broker/database, contracts, synthetic replay smoke test | 8 min |
| 2 | Wearable acquisition + MQTT streaming, verify raw values | 12 min |
| 3 | Admin buffers, worker group, results and command path | 10 min |
| 4 | Quality gate, calibration and shared NN artifact | 10 min |
| 5 | Dashboard and ESP8266 actuator | 12 min |
| 6 | Live integration and failover rehearsal | 8 min |

If short on time: first prove MQTT → admin → worker → command → servo; then add the NN, then quality/metrics refinement. Never disguise a placeholder or heuristic as trained inference. Skip CSV, TLS provisioning (private isolated LAN only), advanced CSS and extra LEDs if needed. Use LED only if servo power/mechanics are a blocker. If Wi-Fi fails, test backend with labelled replay; it is a fallback demonstration, not proof of wireless hardware integration. Do not remove basic validity and watchdog checks.

## 15. Acceptance tests and presentation

| Test | Procedure | Expected result |
| --- | --- | --- |
| Raw acquisition | Scan I2C, inspect PPG/GSR/temp readings | Real values, sensor error flags, no fabricated BPM |
| End-to-end | Connect both MCUs, calibrate with stable contact | Valid inference and physical command acknowledged |
| Load distribution | Publish at least 20 jobs with two healthy workers | Both workers receive jobs over time; no expectation of exact balance |
| Worker failover | `docker compose stop worker2` (or active worker) | Remaining worker processes new jobs; wearable stays connected to broker |
| Worker recovery | `docker compose start worker2` | Worker rejoins shared subscription |
| Bad contact | Lift wearable | Quality warning and unavailable servo position, not false high deviation |
| Network loss | Turn off wearable or broker | Stale data clearly indicated; actuator watchdog enters unavailable within 3 s of last command |
| Duplicate / late result | Inject repeated/older job response in test harness | No score rewind or duplicate side effects |
| Malformed command | Send invalid/out-of-range test payload | MCU rejects it and preserves watchdog behavior |
| Restart | Restart admin | No old stored result drives servo; fresh data is required and the starter model is reloaded |
| Model | Calibrate from real valid windows | Identical model version on both workers; score derived from model output |

Presentation: show the existing wearable and independent wireless pointer. Establish baseline before the live presentation, demonstrate real readings and small detectable deviations if present, disturb contact and show quality rejection, then terminate a worker and show recovery without MCU reconnection. Report actual measured timing, worker counts and quality outcomes, not invented performance figures. There is no guarantee that a relaxed participant will show a significant stress-like change; the quality/failover demonstrations are the reproducible highlights.

## 16. References

- Mosquitto: https://mosquitto.org/documentation/
- MQTT standard: https://mqtt.org/mqtt-specification/
- Paho Python: https://eclipse.dev/paho/files/paho.mqtt.python/html/
- PubSubClient (QoS and buffer limitations): https://github.com/knolleary/pubsubclient
- Valkey: https://valkey.io/topics/
- FastAPI WebSockets: https://fastapi.tiangolo.com/advanced/websockets/
- Docker Compose: https://docs.docker.com/compose/
- scikit-learn MLPRegressor: https://scikit-learn.org/stable/modules/generated/sklearn.neural_network.MLPRegressor.html
- PhysioKit research inspiration: https://github.com/PhysiologicAILab/PhysioKit

## 17. Implementation-agent brief

Implement the MVP in this repository following the contracts above. Inspect existing files first; preserve the original driver-monitoring firmware and keep new sketches separate. Start with Docker services and a labelled replay generator to test the complete message path without hardware. Build/test incrementally, then produce firmware with explicit configuration placeholders and a concise local setup guide. Use real model training and report what was actually tested. Do not introduce paid services, React build tooling, Kubernetes or additional physical hardware. Do not claim clinical validity, lossless delivery, exact-once execution, or full cluster high availability. Prefer simple working code and deterministic fault handling; document any deviations from this specification. Hardware upload, electrode safety checks and real signal validation require the human operator.

## 18. Run the MVP

Use a private LAN. The dashboard and its calibration controls are reachable by LAN peers on port 8000. Valkey stays inside Compose. Stop the synthetic publisher before using the real wearable so the two producers do not alternate sessions for `watch-01`.

### Start the services

1. Create `.env` from `.env.example` if it does not exist. Set a distinct password for each role. The broker startup script generates its password file inside the container and loads the topic ACL from `mosquitto/acl.example`.
2. Run `docker compose up --build -d`, then `docker compose ps`. Check `curl -fsS http://localhost:8000/health`. Open [the dashboard](http://localhost:8000).
3. Once the IR waveform is stable, choose **Start training**. Adaptation starts after 12 valid resting windows, with up to 75 seconds to collect them. The dashboard displays the specific active model version and mapping parameters after training. Clear session to reset the calibration and erase the visible result history.

### Optional synthetic integration testing

The broker disables synthetic replay by default. To run this test, set `ENABLE_SYNTHETIC_REPLAY=1` in your local `.env` and recreate the broker with `docker compose up -d --force-recreate mosquitto`. Restore it to `0` and recreate the broker when finished. From the repository root with Python 3.12:

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install paho-mqtt==2.1.0
set -a
. ./.env
set +a
.venv/bin/python -m tools.replay --commands --bad-contact-after 110
```

The pretrained model can score the replay immediately. Start training promptly to see adaptation before the bad-contact interval. The replay emits a **SYNTHETIC TELEMETRY** label, prints commands with `--commands`, and leaves bad contact active until stopped. Use `--seconds` for a finite run. Stop one worker with `docker compose stop worker2` to observe new jobs on the other worker, then restore it with `docker compose start worker2`. You can run the Python tests with `.venv/bin/python -m pip install -r admin/requirements.txt` followed by `.venv/bin/python -m unittest discover -s tests -v`.

### Prepare the sketches

In **each** sketch folder, copy `secrets.example.h` to `secrets.h` and `server.example.h` to `server.h` if the local files do not already exist. Fill in the Wi-Fi SSID/password and the appropriate MQTT password in `secrets.h`. Put the broker hostname and port in `server.h`. Both local headers are Git-ignored, and the example headers contain placeholders.

On the Mac, run `scutil --get LocalHostName` and append `.local` to its output. Set that name as `MQTT_HOST` on both boards and leave `MQTT_PORT` at `1883`. To verify Bonjour resolution on the Mac, run `dscacheutil -q host -a name "$(scutil --get LocalHostName).local"`. Keep both devices and the Mac on a private LAN that permits peer-to-peer traffic and multicast DNS. The boards resolve the host again on MQTT reconnect, so an ordinary DHCP address change does not require another upload. If the network blocks multicast DNS, use a router-provided DNS hostname or reserve an IP for the Mac in the router and set that in `server.h`.


- **Watch** (`firmware/watch/watch.ino`). Target the ESP32 Dev Module. Install ArduinoJson 7, PubSubClient, SparkFun MAX3010x Pulse and Proximity Sensor Library, and Adafruit MLX90614 with its dependencies. Use `WATCH_PASSWORD` for the wearable’s MQTT password. Use `SERIAL_ONLY = true` for the first bench run. Verify the 115200 baud I2C scan, signal flags, measured sampling rate, contact thresholds and actual GSR ADC type and bit alignment before using real telemetry. The current GSR conversion assumes the MCP3201-compatible alignment described in Section 3.
- **Actuator** (`firmware/actuator/actuator.ino`). Target NodeMCU 1.0 (ESP-12E Module) with PubSubClient. The current sketch drives an eight-LED shift-register bar on D7 (data), D5 (clock), and D6 (latch). Use `SERVO_PASSWORD` for this device. At score 42, four LEDs illuminate in the default bar mode. All eight LEDs blink if the command is unavailable. The legacy MQTT ID remains `servo-01`; use `led_mask` in the acknowledgement to inspect the LED output.
- Follow Section 3 for power and electrode precautions. Keep each device's `secrets.h` and the backend `.env` local.

### Implementation notes

The coordinator stores the versioned autoencoder weights, biases, and scaler as JSON in Valkey. Workers run the forward pass from those numerical parameters and cache only the active version they last used. The score is `clamp(100 × (MSE − resting p95) / max(0.25, resting p95), 0, 100)` before rounding and coordinator smoothing. There is no heuristic score fallback. Live telemetry and inference state share one WebSocket snapshot at 4 Hz. Workers publish inference results and heartbeats independently at approximately 1 Hz.

The MVP uses the broker to distribute complete jobs. Mosquitto's worker ACLs scope each user's status topic, and the coordinator checks the claimed worker ID against the two provisioned workers when accepting a result. Keep both worker credentials within the trusted cluster because the shared results topic does not attest publisher identity to the coordinator.

Real hardware upload and measurements require both devices. CSV export and TLS provisioning are outside the MVP.

### Verification

- Seven Python tests cover raw payload validation, gap and duplicate handling, result freshness and ordering, signal quality, and autoencoder training and scoring.
- A native integration run with Mosquitto 2.1.4 and Valkey 9.2.1 trained on 64 valid synthetic windows. Both workers processed jobs. A test MQTT actuator subscribed and acknowledged a valid command. The remaining worker used the same model after its peer stopped, and the restarted worker rejoined. Bad contact and source loss returned the command to `-1`. Coordinator restart cleared the active model and stale command. The browser displayed live charts and the synthetic-source label.
- Both sketches compiled using Arduino CLI 1.2.2. The watch targeted ESP32 Dev Module with ESP32 core 3.2.0 (942,038 bytes of flash). The actuator targeted NodeMCU 1.0 with ESP8266 core 3.1.2 (248,472 bytes of flash). Hardware still needs bench verification for real sensor data, actual actuator motion, malformed-command handling and the three-second on-device watchdog.
- The five-container Compose deployment passed the synthetic end-to-end test on Apple Silicon with the pinned Mosquitto 2.0.22 and Valkey 8.1.4 images. It trained on 64 valid windows, distributed the first 65 jobs 32/33, and delivered a valid command to an MQTT 3.1.1 actuator test client. Worker stop/rejoin, broker restart and fresh-window recovery, bad contact, source loss, coordinator restart, and wearable-topic ACL enforcement passed. Across 35 trained results captured during that run, median model prediction was 0.084 ms and median worker processing was 2.672 ms. These measurements exclude network latency.

### Dashboard operating modes

Production is the default. It scores fresh usable windows with the active model. Start training collects resting data and updates the model after 12 valid windows, then returns to Production. Select Production mode during training to discard that attempt and continue with the active model. After its first score, the gauge holds the last valid number across brief or prolonged data gaps, with an age label. The held score is for display. The actuator continues to receive the current command and enters its unavailable position on data loss. A new watch session or Clear session clears the held gauge.

The **Score timeline** shows fresh gauge scores over a selected time range. It reports minimum, median, and peak values and highlights sustained elevations from the score history. A return is shown only when enough subsequent scores from the same session and model are near baseline. Use the browser's local time for custom ranges. An elevated period describes a change in the signal pattern. Match it against the recorded timing of a task before drawing a conclusion about the task.

### Publishing the source

Review `git status --short --ignored` and `git add --dry-run .` before a first commit. Local broker credentials, board secrets, and JSONL history exports are ignored. The repository includes the attributed pretrained model weights; recordings and local history remain outside the source tree tracked by Git. Use the example files to configure a new checkout. Keep the running dashboard and plaintext MQTT broker on a private network.
