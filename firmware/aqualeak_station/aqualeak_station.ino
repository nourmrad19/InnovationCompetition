/*
 * AquaLeak station firmware (ESP32, Arduino framework) - prototype version.
 *
 * Measures pressure (0-10 bar transmitter via ADS1115), optional flow pulses (Hall sensor or
 * meter pulse output) and vibration (ADXL345), computes 1-minute statistics, and reports to
 * Huawei Cloud IoTDA over MQTT (Wi-Fi). A fast pressure drop triggers an immediate "event"
 * message. LoRaWAN (RAK3172/SX1276 + ChirpStack) replaces Wi-Fi later without changing the cloud.
 *
 * Libraries: PubSubClient, Adafruit ADS1X15, Adafruit ADXL345, ArduinoJson, (WiFiClientSecure)
 * Copy secrets.example.h to secrets.h and fill it (secrets.h is git-ignored).
 */
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <PubSubClient.h>
#include <Wire.h>
#include <Adafruit_ADS1X15.h>
#include <Adafruit_ADXL345_U.h>
#include <ArduinoJson.h>
#include <time.h>
#include "mbedtls/md.h"
#include "secrets.h"   // WIFI_SSID, WIFI_PASS, IOTDA_HOST, DEVICE_ID, DEVICE_SECRET, NODE_ID

// ---------- settings ----------
const uint32_t SAMPLE_MS = 1000;          // pressure every second
const uint32_t REPORT_S = 60;             // summary every minute (prototype; LoRa: 10-15 min)
const float EVENT_DROP_BAR_S = 0.3f;      // local burst trigger: drop faster than 0.3 bar/s
const float P_MAX_BAR = 10.0f;            // transmitter range 0-10 bar, 0.5-4.5 V
const int FLOW_PIN = 27;                  // pulse input (optional)
const float LITRES_PER_PULSE = 1.0f / 450.0f;   // YF-S201 hall sensor (7.5 Hz per L/min); set to your meter

Adafruit_ADS1115 ads;
Adafruit_ADXL345_Unified accel(12345);
WiFiClientSecure tls;
PubSubClient mqtt(tls);
volatile uint32_t pulses = 0;
void IRAM_ATTR onPulse() { pulses++; }

struct Stats { float sum = 0, sum2 = 0, mn = 1e9, mx = -1e9, maxDrop = 0, vib = 0; int n = 0; } st;
float lastP = NAN;
RTC_DATA_ATTR uint32_t bootCount = 0;

float readPressureBar() {
  int16_t raw = ads.readADC_SingleEnded(0);
  float v = ads.computeVolts(raw);            // through a 2:3 divider if the sensor is 5 V
  float bar = (v - 0.5f) / 4.0f * P_MAX_BAR;
  return bar < 0 ? 0 : bar;
}

float readVibration() {                       // RMS of 32 quick samples minus gravity
  sensors_event_t e; float acc = 0;
  for (int i = 0; i < 32; i++) { accel.getEvent(&e);
    float a = sqrt(e.acceleration.x * e.acceleration.x + e.acceleration.y * e.acceleration.y +
                   e.acceleration.z * e.acceleration.z) - 9.81f; acc += a * a; }
  return sqrt(acc / 32);
}

// IoTDA MQTT password = HMAC-SHA256(key = timestamp YYYYMMDDHH, msg = device secret)
String iotdaPassword(const String& ts) {
  byte out[32]; mbedtls_md_context_t ctx;
  mbedtls_md_init(&ctx); mbedtls_md_setup(&ctx, mbedtls_md_info_from_type(MBEDTLS_MD_SHA256), 1);
  mbedtls_md_hmac_starts(&ctx, (const unsigned char*)ts.c_str(), ts.length());
  mbedtls_md_hmac_update(&ctx, (const unsigned char*)DEVICE_SECRET, strlen(DEVICE_SECRET));
  mbedtls_md_hmac_finish(&ctx, out); mbedtls_md_free(&ctx);
  char hex[65]; for (int i = 0; i < 32; i++) sprintf(hex + 2 * i, "%02x", out[i]);
  return String(hex);
}

void connectCloud() {
  if (WiFi.status() != WL_CONNECTED) {
    WiFi.begin(WIFI_SSID, WIFI_PASS);
    for (int i = 0; i < 40 && WiFi.status() != WL_CONNECTED; i++) delay(250);
  }
  if (mqtt.connected()) return;
  struct tm t; getLocalTime(&t);
  char ts[11]; strftime(ts, sizeof ts, "%Y%m%d%H", &t);
  String clientId = String(DEVICE_ID) + "_0_0_" + ts;
  tls.setInsecure();                          // prototype only: load the IoTDA CA certificate in production
  mqtt.setServer(IOTDA_HOST, 8883);
  mqtt.setBufferSize(1024);
  mqtt.connect(clientId.c_str(), DEVICE_ID, iotdaPassword(ts).c_str());
}

void report(bool event) {
  if (st.n == 0) return;
  float mean = st.sum / st.n;
  float sd = sqrt(max(0.0f, st.sum2 / st.n - mean * mean));
  float flow_m3h = pulses * LITRES_PER_PULSE / 1000.0f * 3600.0f / REPORT_S; pulses = 0;
  JsonDocument doc;
  JsonObject p = doc["services"][0]["properties"].to<JsonObject>();
  doc["services"][0]["service_id"] = "Hydraulics";
  p["pressure_m"] = mean * 10.197f;           // bar -> metres of water (what the AI uses)
  p["pressure_min_bar"] = st.mn; p["pressure_max_bar"] = st.mx; p["pressure_sd_bar"] = sd;
  p["max_drop_bar_s"] = st.maxDrop; p["flow_m3h"] = flow_m3h; p["vibration"] = st.vib;
  p["battery_v"] = analogReadMilliVolts(35) * 2 / 1000.0f; p["rssi_dbm"] = WiFi.RSSI();
  p["msg_type"] = event ? "event" : "normal"; p["node"] = NODE_ID;
  char buf[512]; size_t n = serializeJson(doc, buf);
  String topic = String("$oc/devices/") + DEVICE_ID + "/sys/properties/report";
  connectCloud();
  if (!mqtt.publish(topic.c_str(), buf, n)) {
    // TODO: keep in a ring buffer (RTC/SPIFFS) and resend later
  }
  st = Stats();
}

void setup() {
  Serial.begin(115200); bootCount++;
  Wire.begin(); ads.begin(); ads.setGain(GAIN_ONE); accel.begin();
  pinMode(FLOW_PIN, INPUT_PULLUP); attachInterrupt(FLOW_PIN, onPulse, FALLING);
  configTime(0, 0, "pool.ntp.org");
  connectCloud();
}

void loop() {
  static uint32_t lastSample = 0, lastReport = 0;
  uint32_t now = millis();
  if (now - lastSample >= SAMPLE_MS) {
    lastSample = now;
    float p = readPressureBar();
    st.sum += p; st.sum2 += p * p; st.n++; st.mn = min(st.mn, p); st.mx = max(st.mx, p);
    if (!isnan(lastP)) {
      float drop = (lastP - p) / (SAMPLE_MS / 1000.0f);
      st.maxDrop = max(st.maxDrop, drop);
      if (drop > EVENT_DROP_BAR_S) { st.vib = readVibration(); report(true); lastReport = now; }
    }
    lastP = p;
  }
  if (now - lastReport >= REPORT_S * 1000UL) { st.vib = readVibration(); report(false); lastReport = now; }
  mqtt.loop();
}
