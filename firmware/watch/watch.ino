#include <Arduino.h>
#include <ESPmDNS.h>
#include <ArduinoJson.h>
#include <Adafruit_MLX90614.h>
#include <MAX30105.h>
#include <PubSubClient.h>
#include <SPI.h>
#include <WiFi.h>
#include <Wire.h>
#include <atomic>
#include <esp_timer.h>
#include <esp_random.h>
#include "secrets.h"
#include "server.h"

constexpr uint8_t GSR_CS = 5;
constexpr bool SERIAL_ONLY = false;
constexpr unsigned SAMPLE_COUNT = 25;
constexpr unsigned SAMPLE_US = 10000;
constexpr unsigned CONTACT_IR_MIN = 4000;
constexpr char RAW[] = "physioguard/raw/watch-01";
constexpr char STATUS_TOPIC[] = "physioguard/status/watch-01";
constexpr char OFFLINE[] = "{\"device_id\":\"watch-01\",\"state\":\"offline\"}";

struct Batch {
  uint32_t ir[SAMPLE_COUNT], red[SAMPLE_COUNT];
  uint16_t gsr[SAMPLE_COUNT];
  uint32_t first, sequence, tempSequence, tempAge;
  uint64_t timeMs;
  float temperature;
  bool ppgOk, gsrOk, tempOk;
};

MAX30105 ppg;
Adafruit_MLX90614 thermometer;
QueueHandle_t outgoing;
WiFiClient transport;
PubSubClient mqtt(transport);
std::atomic<uint32_t> drops{0}, publishFailures{0}, centiHz{0};
char bootId[17];
bool hasPpg, hasTemp;
char frame[4096];

uint16_t readGsr() {
  SPI.beginTransaction(SPISettings(1000000, MSBFIRST, SPI_MODE0));
  digitalWrite(GSR_CS, LOW);
  uint16_t word = SPI.transfer16(0);
  digitalWrite(GSR_CS, HIGH);
  SPI.endTransaction();
  return (word >> 1) & 0x0FFF;
}

void acquire(void*) {
  Batch batch{};
  uint32_t sequence = 0, sampleIndex = 0, tempSequence = 0, measured = 0;
  unsigned count = 0;
  uint64_t lastSample = 0, tempAt = 0;
  uint64_t started = esp_timer_get_time(), nextTemp = started;
  float temperature = NAN;
  while (true) {
    uint64_t now = esp_timer_get_time();
    if (hasPpg) {
      unsigned ready = ppg.check();
      if (ready > 1) {
        // A backlog cannot be paired with historical GSR readings.
        while (ppg.available()) ppg.nextSample();
        drops += count + ready;
        sampleIndex += ready;
        count = 0;
        lastSample = now;
      }
    }
    if ((hasPpg && ppg.available()) || (!hasPpg && now - lastSample >= SAMPLE_US)) {
      if (lastSample && now - lastSample >= SAMPLE_US * 2) {
        uint32_t missing = (now - lastSample) / SAMPLE_US - 1;
        drops += count + missing;
        sampleIndex += missing;
        count = 0;
      }
      lastSample = now;
      if (count == 0) {
        batch.timeMs = now / 1000;
        batch.first = sampleIndex;
        batch.temperature = temperature;
        batch.tempSequence = tempSequence;
        batch.tempAge = tempAt ? (now - tempAt) / 1000 : UINT32_MAX;
        batch.tempOk = isfinite(temperature) && temperature >= 15 && temperature <= 50 && batch.tempAge <= 1500;
        batch.ppgOk = hasPpg;
        batch.gsrOk = true;
      }
      batch.ir[count] = hasPpg ? ppg.getFIFOIR() : 0;
      batch.red[count] = hasPpg ? ppg.getFIFORed() : 0;
      if (hasPpg) ppg.nextSample();
      batch.gsr[count] = readGsr();
      batch.ppgOk &= batch.ir[count] >= CONTACT_IR_MIN && batch.ir[count] < 260000 &&
                     batch.red[count] >= 1000 && batch.red[count] < 260000;
      batch.gsrOk &= batch.gsr[count] > 0 && batch.gsr[count] < 4095;
      ++sampleIndex;
      ++measured;
      if (++count == SAMPLE_COUNT) {
        batch.sequence = sequence++;
        if (xQueueSend(outgoing, &batch, 0) != pdTRUE) {
          Batch discarded;
          if (xQueueReceive(outgoing, &discarded, 0) == pdTRUE) drops += SAMPLE_COUNT;
          if (xQueueSend(outgoing, &batch, 0) != pdTRUE) drops += SAMPLE_COUNT;
        }
        count = 0;
      }
    }
    if (now >= nextTemp) {
      nextTemp = now + 500000;
      if (hasTemp) {
        temperature = thermometer.readObjectTempC();
        tempAt = esp_timer_get_time();
        ++tempSequence;
      }
    }
    if (now - started >= 1000000) {
      centiHz = (uint64_t)measured * 100000000 / (now - started);
      started = now;
      measured = 0;
    }
    vTaskDelay(1);
  }
}

bool sendBatch(const Batch& batch) {
  JsonDocument doc;
  doc["v"] = 1;
  doc["device_id"] = "watch-01";
  doc["boot_id"] = bootId;
  doc["seq"] = batch.sequence;
  doc["first_sample"] = batch.first;
  doc["t0_ms"] = batch.timeMs;
  doc["sample_rate_hz"] = 100;
  doc["temp_seq"] = batch.tempSequence;
  doc["temp_age_ms"] = batch.tempAge;
  if (batch.tempOk) doc["temp_c"] = batch.temperature;
  else doc["temp_c"] = nullptr;
  doc["dropped_samples"] = drops.load();
  JsonObject valid = doc["valid"].to<JsonObject>();
  valid["ppg"] = batch.ppgOk;
  valid["gsr"] = batch.gsrOk;
  valid["temp"] = batch.tempOk;
  JsonArray ir = doc["ir"].to<JsonArray>();
  JsonArray red = doc["red"].to<JsonArray>();
  JsonArray gsr = doc["gsr"].to<JsonArray>();
  for (unsigned i = 0; i < SAMPLE_COUNT; ++i) {
    ir.add(batch.ir[i]);
    red.add(batch.red[i]);
    gsr.add(batch.gsr[i]);
  }
  size_t length = serializeJson(doc, frame);
  return length && length < sizeof(frame) && mqtt.publish(RAW, (const uint8_t*)frame, length, false);
}

void heartbeat() {
  JsonDocument doc;
  doc["device_id"] = "watch-01";
  doc["state"] = "online";
  doc["measured_rate_hz"] = centiHz.load() / 100.0;
  doc["publish_failures"] = publishFailures.load();
  doc["dropped_samples"] = drops.load();
  doc["ppg_detected"] = hasPpg;
  doc["temp_detected"] = hasTemp;
  serializeJson(doc, frame);
  if (!mqtt.publish(STATUS_TOPIC, frame, true)) ++publishFailures;
}

bool configureBroker() {
  IPAddress address;
  if (!address.fromString(MQTT_HOST)) {
    String host(MQTT_HOST);
    if (host.endsWith(".local")) {
      static bool mdnsStarted = false;
      if (!mdnsStarted) mdnsStarted = MDNS.begin("physioguard-watch-01");
      if (mdnsStarted) address = MDNS.queryHost(host.substring(0, host.length() - 6), 1500);
    } else {
      WiFi.hostByName(MQTT_HOST, address);
    }
  }
  if (address == IPAddress(0, 0, 0, 0)) {
    Serial.printf("Cannot resolve MQTT host %s\n", MQTT_HOST);
    return false;
  }
  mqtt.setServer(address, MQTT_PORT);
  Serial.printf("MQTT broker %s -> %s:%u\n", MQTT_HOST, address.toString().c_str(), MQTT_PORT);
  return true;
}

void setup() {
  Serial.begin(115200);
  snprintf(bootId, sizeof(bootId), "%08lx%08lx", (unsigned long)esp_random(), (unsigned long)esp_random());
  Wire.begin(21, 22, 100000);
  for (uint8_t address = 8; address < 120; ++address) {
    Wire.beginTransmission(address);
    if (Wire.endTransmission() == 0) Serial.printf("I2C device 0x%02x\n", address);
  }
  hasPpg = ppg.begin(Wire, I2C_SPEED_STANDARD);
  if (hasPpg) ppg.setup(0x24, 4, 2, 400, 411, 4096);
  hasTemp = thermometer.begin(0x5A, &Wire);
  Wire.setClock(100000);
  pinMode(GSR_CS, OUTPUT);
  digitalWrite(GSR_CS, HIGH);
  SPI.begin(18, 19, -1, GSR_CS);
  outgoing = xQueueCreate(6, sizeof(Batch));
  if (!outgoing || xTaskCreatePinnedToCore(acquire, "sensors", 6144, nullptr, 2, nullptr, 0) != pdPASS) {
    Serial.println("Could not start sensor task");
    if (outgoing) vQueueDelete(outgoing);
    outgoing = nullptr;
    return;
  }
  if (SERIAL_ONLY) {
    Serial.println("Serial-only mode: Wi-Fi and MQTT disabled");
    return;
  }
  Serial.printf("Joining Wi-Fi; MQTT endpoint %s:%u\n", MQTT_HOST, MQTT_PORT);
  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  mqtt.setSocketTimeout(2);
  if (!mqtt.setBufferSize(4096)) Serial.println("MQTT buffer allocation failed");
}

void loop() {
  static uint32_t tried = 0, reported = 0, printed = 0;
  static bool first = true;
  static uint32_t wifiReported = 0;
  static wl_status_t lastWifi = WL_IDLE_STATUS;
  if (!outgoing) { delay(250); return; }
  uint32_t now = millis();
  const wl_status_t wifi = WiFi.status();
  if (!SERIAL_ONLY && (wifi != lastWifi || (wifi != WL_CONNECTED && now - wifiReported >= 5000))) {
    wifiReported = now;
    lastWifi = wifi;
    if (wifi == WL_CONNECTED) Serial.printf("Wi-Fi connected, watch IP %s\n", WiFi.localIP().toString().c_str());
    else Serial.printf("Wi-Fi not connected, status=%d\n", static_cast<int>(wifi));
  }
  if (!SERIAL_ONLY && wifi == WL_CONNECTED && !mqtt.connected() && (first || now - tried >= 3000)) {
    first = false;
    tried = now;
    if (!configureBroker()) { delay(1); return; }
    if (mqtt.connect("watch-01", "watch-01", MQTT_PASSWORD, STATUS_TOPIC, 1, true, OFFLINE)) {
      Serial.println("MQTT connected as watch-01");
      heartbeat();
      reported = millis();
    } else {
      Serial.printf("MQTT connect failed, state=%d\n", mqtt.state());
    }
  }
  if (mqtt.connected()) {
    mqtt.loop();
    if (millis() - reported >= 1000) {
      heartbeat();
      reported = millis();
    }
  }
  Batch batch;
  if (xQueueReceive(outgoing, &batch, 0) == pdTRUE) {
    if (millis() - printed >= 1000) {
      Serial.printf("IR=%lu red=%lu GSR=%u temp=%.2f flags=%d%d%d rate=%.2f dropped=%lu\n",
                    (unsigned long)batch.ir[0], (unsigned long)batch.red[0], batch.gsr[0], batch.temperature,
                    batch.ppgOk, batch.gsrOk, batch.tempOk, centiHz.load() / 100.0, (unsigned long)drops.load());
      printed = millis();
    }
    if (!SERIAL_ONLY) {
      if (!mqtt.connected() || (uint64_t)esp_timer_get_time() / 1000 - batch.timeMs > 650) {
        drops += SAMPLE_COUNT;
      } else if (!sendBatch(batch)) {
        ++publishFailures;
        drops += SAMPLE_COUNT;
      }
    }
  }
  delay(1);
}
