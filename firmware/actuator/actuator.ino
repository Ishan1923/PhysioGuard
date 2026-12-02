// #include <Arduino.h>
// #include <ESP8266WiFi.h>
// #include <PubSubClient.h>
// #include <Servo.h>
// #include "secrets.h"

// constexpr uint8_t SERVO_PIN = 14; // D5 on NodeMCU
// constexpr uint8_t LED_PIN = 12;   // D6 on NodeMCU
// constexpr bool USE_SERVO = true;
// constexpr char COMMAND[] = "physioguard/command/servo-01";
// constexpr char STATUS_TOPIC[] = "physioguard/status/servo-01";
// constexpr char ACK[] = "physioguard/ack/servo-01";
// constexpr char ONLINE[] = "{\"device_id\":\"servo-01\",\"state\":\"online\"}";
// constexpr char OFFLINE[] = "{\"device_id\":\"servo-01\",\"state\":\"offline\"}";

// Servo pointer;
// WiFiClient transport;
// PubSubClient mqtt(transport);
// int applied = -1;
// uint32_t lastCommand = 0;

// void apply(int score, bool report) {
//   int angle = score < 0 ? 0 : (50 + 8 * score + 2) / 5;
//   if (USE_SERVO && score != applied) pointer.write(angle);
//   applied = score;
//   if (report && mqtt.connected()) {
//     char payload[85];
//     snprintf(payload, sizeof(payload), "{\"device_id\":\"servo-01\",\"score\":%d,\"angle\":%d}", score, angle);
//     mqtt.publish(ACK, payload);
//   }
// }

// void receive(char* topic, uint8_t* data, unsigned length) {
//   if (strcmp(topic, COMMAND) || length == 0 || length > 3) return;
//   if (length == 2 && data[0] == '-' && data[1] == '1') {
//     lastCommand = millis();
//     apply(-1, true);
//     return;
//   }
//   if (length > 1 && data[0] == '0') return;
//   int score = 0;
//   for (unsigned i = 0; i < length; ++i) {
//     if (data[i] < '0' || data[i] > '9') return;
//     score = score * 10 + data[i] - '0';
//   }
//   if (score > 100) return;
//   lastCommand = millis();
//   apply(score, true);
// }

// void setup() {
//   pinMode(LED_PIN, OUTPUT);
//   if (USE_SERVO) {
//     pointer.attach(SERVO_PIN);
//     pointer.write(0);
//   }
//   WiFi.persistent(false);
//   WiFi.mode(WIFI_STA);
//   WiFi.setAutoReconnect(true);
//   WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
//   mqtt.setServer(MQTT_HOST, 1883);
//   mqtt.setSocketTimeout(1);
//   mqtt.setCallback(receive);
// }

// void loop() {
//   static uint32_t attempted = 0, reported = 0;
//   static bool first = true;
//   uint32_t now = millis();
//   if (WiFi.status() != WL_CONNECTED || !mqtt.connected() || now - lastCommand >= 3000) {
//     if (applied != -1) apply(-1, true);
//   }
//   analogWrite(LED_PIN, applied < 0 ? ((now / 500) % 2 ? 150 : 0) : 20 + applied * 235 / 100);
//   if (WiFi.status() == WL_CONNECTED && !mqtt.connected() && (first || now - attempted >= 3000)) {
//     first = false;
//     attempted = now;
//     if (mqtt.connect("servo-01", "servo-01", MQTT_PASSWORD, STATUS_TOPIC, 1, true, OFFLINE)) {
//       if (!mqtt.subscribe(COMMAND, 1)) mqtt.disconnect();
//       else {
//         mqtt.publish(STATUS_TOPIC, ONLINE, true);
//         reported = millis();
//       }
//     }
//   }
//   if (mqtt.connected()) {
//     if (!mqtt.loop() && applied != -1) apply(-1, false);
//     if (millis() - reported >= 1000) {
//       mqtt.publish(STATUS_TOPIC, ONLINE, true);
//       reported = millis();
//     }
//   }
//   delay(2);
// }




#include <Arduino.h>
#include <ESP8266WiFi.h>
#include <PubSubClient.h>
#include "secrets.h"
#include "server.h"

// ================= GPIO CONFIGURATION =================

constexpr uint8_t DATA_PIN  = 13;  // D7
constexpr uint8_t CLOCK_PIN = 14;  // D5
constexpr uint8_t LATCH_PIN = 12;  // D6

// ================= DISPLAY CONFIGURATION =================

// false = LED bar graph
// true  = actual binary representation
constexpr bool BINARY_MODE = false;

// Change these if required after testing your board.
constexpr bool ACTIVE_LOW = false;
constexpr bool REVERSE_BITS = false;

// ================= MQTT CONFIGURATION =================

constexpr char COMMAND[] =
    "physioguard/command/servo-01";

constexpr char STATUS_TOPIC[] =
    "physioguard/status/servo-01";

constexpr char ACK[] =
    "physioguard/ack/servo-01";

constexpr char ONLINE[] =
    "{\"device_id\":\"servo-01\",\"state\":\"online\"}";

constexpr char OFFLINE[] =
    "{\"device_id\":\"servo-01\",\"state\":\"offline\"}";

// ================= GLOBAL VARIABLES =================

WiFiClient transport;
PubSubClient mqtt(transport);

int applied = -1;
int lastMask = -1;

uint32_t lastCommand = 0;

constexpr uint32_t COMMAND_TIMEOUT = 3000;

// ================= SHIFT REGISTER =================

uint8_t reverseBits(uint8_t value) {
    uint8_t result = 0;

    for (int i = 0; i < 8; i++) {
        result = (result << 1) | (value & 1);
        value >>= 1;
    }

    return result;
}

void writeRegister(uint8_t value) {

    if (REVERSE_BITS) {
        value = reverseBits(value);
    }

    if (ACTIVE_LOW) {
        value = ~value;
    }

    // Avoid unnecessary register updates
    if (lastMask == value) {
        return;
    }

    digitalWrite(LATCH_PIN, LOW);

    shiftOut(
        DATA_PIN,
        CLOCK_PIN,
        MSBFIRST,
        value
    );

    digitalWrite(LATCH_PIN, HIGH);

    lastMask = value;
}

// ================= SCORE CONVERSION =================

uint8_t scoreToMask(int score) {

    if (score < 0) {
        return 0;
    }

    score = constrain(score, 0, 100);

    // Display actual integer in binary
    if (BINARY_MODE) {
        return static_cast<uint8_t>(score);
    }

    // Convert score into 0-8 illuminated LEDs
    int ledCount = (score * 8 + 99) / 100;

    // Generate cumulative bitmask
    return static_cast<uint8_t>(
        (1U << ledCount) - 1U
    );
}

// ================= ACTUATOR OUTPUT =================

void apply(int score, bool report) {

    applied = score;

    uint8_t mask = scoreToMask(score);

    if (score >= 0) {
        writeRegister(mask);
    }

    if (report && mqtt.connected()) {

        // Retained for compatibility with existing backend.
        // This is a nominal angle, not a measured servo output.
        int angle = score < 0
            ? 0
            : (50 + 8 * score + 2) / 5;

        char payload[160];

        snprintf(
            payload,
            sizeof(payload),
            "{\"device_id\":\"servo-01\","
            "\"score\":%d,"
            "\"angle\":%d,"
            "\"led_mask\":%u}",
            score,
            angle,
            static_cast<unsigned>(mask)
        );

        mqtt.publish(ACK, payload);
    }

    Serial.print("Score: ");
    Serial.print(score);

    Serial.print(" | LED mask: ");

    for (int i = 7; i >= 0; i--) {
        Serial.print((mask >> i) & 1);
    }

    Serial.println();
}

// ================= MQTT CALLBACK =================

void receive(
    char* topic,
    uint8_t* data,
    unsigned length
) {

    if (strcmp(topic, COMMAND) != 0 ||
        length == 0 ||
        length > 3) {
        return;
    }

    // Unavailable or invalid physiological data
    if (length == 2 &&
        data[0] == '-' &&
        data[1] == '1') {

        lastCommand = millis();

        apply(-1, true);

        return;
    }

    // Reject unnecessary leading zeros
    if (length > 1 && data[0] == '0') {
        return;
    }

    int score = 0;

    for (unsigned i = 0; i < length; i++) {

        if (data[i] < '0' || data[i] > '9') {
            return;
        }

        score = score * 10 + data[i] - '0';
    }

    if (score > 100) {
        return;
    }

    lastCommand = millis();

    apply(score, true);
}

// ================= INITIALIZATION =================

void setup() {

    Serial.begin(115200);

    pinMode(DATA_PIN, OUTPUT);
    pinMode(CLOCK_PIN, OUTPUT);
    pinMode(LATCH_PIN, OUTPUT);

    digitalWrite(DATA_PIN, LOW);
    digitalWrite(CLOCK_PIN, LOW);
    digitalWrite(LATCH_PIN, LOW);

    // Initially switch off all LEDs
    writeRegister(0x00);

    WiFi.persistent(false);
    WiFi.mode(WIFI_STA);
    WiFi.setAutoReconnect(true);

    WiFi.begin(WIFI_SSID, WIFI_PASSWORD);

    mqtt.setSocketTimeout(1);
    mqtt.setCallback(receive);

    Serial.println("PhysioGuard LED actuator started.");
}

// ================= MAIN LOOP =================

void loop() {

    static uint32_t attempted = 0;
    static uint32_t reported = 0;
    static bool first = true;

    uint32_t now = millis();

    // Communication watchdog
    if (WiFi.status() != WL_CONNECTED ||
        !mqtt.connected() ||
        now - lastCommand >= COMMAND_TIMEOUT) {

        if (applied != -1) {
            apply(-1, true);
        }
    }

    // Invalid data: blink all eight LEDs
    if (applied < 0) {

        bool blinkState = (now / 500) % 2;

        writeRegister(
            blinkState ? 0xFF : 0x00
        );

    } else {

        writeRegister(scoreToMask(applied));
    }

    // MQTT reconnection
    if (WiFi.status() == WL_CONNECTED &&
        !mqtt.connected() &&
        (first || now - attempted >= 3000)) {

        first = false;
        attempted = now;

        IPAddress address;
        if (!address.fromString(MQTT_HOST) && !WiFi.hostByName(MQTT_HOST, address, 1500)) {
            Serial.printf("Cannot resolve MQTT host %s\n", MQTT_HOST);
            return;
        }
        mqtt.setServer(address, MQTT_PORT);
        Serial.printf("MQTT broker %s -> %s:%u\n", MQTT_HOST, address.toString().c_str(), MQTT_PORT);

        if (mqtt.connect(
                "servo-01",
                "servo-01",
                MQTT_PASSWORD,
                STATUS_TOPIC,
                1,
                true,
                OFFLINE
            )) {

            if (!mqtt.subscribe(COMMAND, 1)) {

                mqtt.disconnect();

            } else {

                mqtt.publish(
                    STATUS_TOPIC,
                    ONLINE,
                    true
                );

                reported = millis();

                Serial.println("MQTT connected.");
            }
        }
    }

    if (mqtt.connected()) {

        if (!mqtt.loop() && applied != -1) {
            apply(-1, false);
        }

        if (millis() - reported >= 1000) {

            mqtt.publish(
                STATUS_TOPIC,
                ONLINE,
                true
            );

            reported = millis();
        }
    }

    delay(2);
}
